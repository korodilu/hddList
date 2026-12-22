namespace HddList.Core.Models;

public sealed record DriveHistoryEntry(
    long Id,
    string DriveId,
    DateTimeOffset SeenAtUtc,
    string DriveLetter,
    string VolumeLabel,
    long TotalBytes,
    long UsedBytes)
{
    public long FreeBytes => Math.Max(0, TotalBytes - UsedBytes);
}
