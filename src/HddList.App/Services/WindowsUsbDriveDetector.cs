using System.Globalization;
using System.Management;
using HddList.Core.Models;
using HddList.Core.Services;

namespace HddList.App.Services;

public sealed class WindowsUsbDriveDetector : IUsbDriveDetector
{
    public Task<IReadOnlyList<DetectedDrive>> DetectAsync(CancellationToken cancellationToken = default) =>
        Task.Run(() => Detect(cancellationToken), cancellationToken);

    private static IReadOnlyList<DetectedDrive> Detect(CancellationToken cancellationToken)
    {
        var drives = new Dictionary<string, DetectedDrive>(StringComparer.OrdinalIgnoreCase);
        using var diskSearcher = new ManagementObjectSearcher(
            "SELECT DeviceID, Model, SerialNumber, InterfaceType, PNPDeviceID FROM Win32_DiskDrive");
        using var diskCollection = diskSearcher.Get();

        foreach (ManagementObject disk in diskCollection)
        {
            using (disk)
            {
                cancellationToken.ThrowIfCancellationRequested();
                if (!IsUsbDisk(disk))
                {
                    continue;
                }

                var diskId = GetString(disk, "DeviceID");
                if (diskId.Length == 0)
                {
                    continue;
                }

                var model = GetString(disk, "Model");
                var diskSerial = GetString(disk, "SerialNumber");
                using var partitionSearcher = new ManagementObjectSearcher(
                    $"ASSOCIATORS OF {{Win32_DiskDrive.DeviceID='{EscapeWql(diskId)}'}} " +
                    "WHERE AssocClass = Win32_DiskDriveToDiskPartition");
                using var partitionCollection = partitionSearcher.Get();

                foreach (ManagementObject partition in partitionCollection)
                {
                    using (partition)
                    {
                        cancellationToken.ThrowIfCancellationRequested();
                        var partitionId = GetString(partition, "DeviceID");
                        if (partitionId.Length == 0)
                        {
                            continue;
                        }

                        using var volumeSearcher = new ManagementObjectSearcher(
                            $"ASSOCIATORS OF {{Win32_DiskPartition.DeviceID='{EscapeWql(partitionId)}'}} " +
                            "WHERE AssocClass = Win32_LogicalDiskToPartition");
                        using var volumeCollection = volumeSearcher.Get();

                        foreach (ManagementObject volume in volumeCollection)
                        {
                            using (volume)
                            {
                                cancellationToken.ThrowIfCancellationRequested();
                                var volumeId = GetString(volume, "DeviceID");
                                var totalBytes = GetInt64(volume, "Size");
                                if (volumeId.Length == 0 || totalBytes <= 0)
                                {
                                    continue;
                                }

                                var freeBytes = Math.Clamp(GetInt64(volume, "FreeSpace"), 0, totalBytes);
                                var volumeSerial = GetString(volume, "VolumeSerialNumber");
                                var id = volumeSerial.Length > 0
                                    ? $"volume:{volumeSerial}"
                                    : diskSerial.Length > 0
                                        ? $"disk:{diskSerial}:{volumeId}"
                                        : $"letter:{volumeId}";
                                var driveLetter = volumeId.EndsWith('\\') ? volumeId : volumeId + "\\";

                                drives[id] = new DetectedDrive(
                                    id,
                                    driveLetter,
                                    GetString(volume, "VolumeName"),
                                    model,
                                    diskSerial,
                                    GetString(volume, "FileSystem"),
                                    totalBytes,
                                    freeBytes);
                            }
                        }
                    }
                }
            }
        }

        return drives.Values.OrderBy(drive => drive.DriveLetter, StringComparer.OrdinalIgnoreCase).ToList();
    }

    private static bool IsUsbDisk(ManagementObject disk)
    {
        var interfaceType = GetString(disk, "InterfaceType");
        var pnpDeviceId = GetString(disk, "PNPDeviceID");
        return interfaceType.Equals("USB", StringComparison.OrdinalIgnoreCase)
            || pnpDeviceId.Contains("USB", StringComparison.OrdinalIgnoreCase);
    }

    private static string GetString(ManagementBaseObject instance, string propertyName)
    {
        var value = instance[propertyName];
        return value is null or DBNull
            ? string.Empty
            : Convert.ToString(value, CultureInfo.InvariantCulture)?.Trim() ?? string.Empty;
    }

    private static long GetInt64(ManagementBaseObject instance, string propertyName)
    {
        var value = instance[propertyName];
        if (value is null or DBNull)
        {
            return 0;
        }

        var unsigned = Convert.ToUInt64(value, CultureInfo.InvariantCulture);
        return unsigned > long.MaxValue ? long.MaxValue : (long)unsigned;
    }

    private static string EscapeWql(string value) =>
        value.Replace("\\", "\\\\").Replace("'", "\\'");
}
