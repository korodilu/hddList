namespace HddList.Core.Models;

public sealed record ScanResult(
    int DirectoryCount,
    int FileCount,
    int ErrorCount,
    IReadOnlyList<string> Errors);
