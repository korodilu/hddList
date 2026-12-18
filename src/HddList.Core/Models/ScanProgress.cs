namespace HddList.Core.Models;

public sealed record ScanProgress(int DirectoryCount, int FileCount, string CurrentPath);
