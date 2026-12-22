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
        using var volumeSearcher = new ManagementObjectSearcher(
            "SELECT DeviceID, VolumeName, VolumeSerialNumber, FileSystem, Size, FreeSpace FROM Win32_LogicalDisk");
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

                var volumeSerial = GetString(volume, "VolumeSerialNumber");
                var volumeLabel = GetString(volume, "VolumeName");
                var fileSystem = GetString(volume, "FileSystem");
                var freeBytes = Math.Clamp(GetInt64(volume, "FreeSpace"), 0, totalBytes);
                var driveLetter = volumeId.EndsWith('\\') ? volumeId : volumeId + "\\";

                try
                {
                    using var partitionCollection = volume.GetRelated("Win32_DiskPartition");
                    foreach (ManagementObject partition in partitionCollection)
                    {
                        using (partition)
                        {
                            cancellationToken.ThrowIfCancellationRequested();
                            using var diskCollection = partition.GetRelated("Win32_DiskDrive");
                            foreach (ManagementObject disk in diskCollection)
                            {
                                using (disk)
                                {
                                    cancellationToken.ThrowIfCancellationRequested();
                                    if (!IsUsbDisk(disk))
                                    {
                                        continue;
                                    }

                                    var diskSerial = GetString(disk, "SerialNumber");
                                    var id = volumeSerial.Length > 0
                                        ? $"volume:{volumeSerial}"
                                        : diskSerial.Length > 0
                                            ? $"disk:{diskSerial}:{volumeId}"
                                            : $"letter:{volumeId}";

                                    drives[id] = new DetectedDrive(
                                        id,
                                        driveLetter,
                                        volumeLabel,
                                        GetString(disk, "Model"),
                                        diskSerial,
                                        fileSystem,
                                        totalBytes,
                                        freeBytes);
                                }
                            }
                        }
                    }
                }
                catch (ManagementException exception) when (exception.ErrorCode == ManagementStatus.NotFound)
                {
                    continue;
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
}
