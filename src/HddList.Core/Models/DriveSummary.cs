namespace HddList.Core.Models;

public sealed record DriveSummary(
    string Id,
    string Model,
    string SerialNumber,
    string DriveLetter,
    string VolumeLabel,
    string FileSystem,
    long TotalBytes,
    long UsedBytes,
    DateTimeOffset FirstSeenUtc,
    DateTimeOffset LastSeenUtc,
    DateTimeOffset? LastScanUtc)
{
    public long FreeBytes => Math.Max(0, TotalBytes - UsedBytes);
    public bool HasStructure => LastScanUtc.HasValue;
}
