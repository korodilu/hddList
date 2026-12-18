namespace HddList.Core.Models;

public sealed record DetectedDrive(
    string Id,
    string DriveLetter,
    string VolumeLabel,
    string Model,
    string SerialNumber,
    string FileSystem,
    long TotalBytes,
    long FreeBytes)
{
    public long UsedBytes => Math.Max(0, TotalBytes - FreeBytes);
}
