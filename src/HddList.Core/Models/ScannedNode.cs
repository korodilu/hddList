namespace HddList.Core.Models;

public sealed record ScannedNode(
    long Key,
    long? ParentKey,
    string Name,
    bool IsDirectory,
    long? SizeBytes);
