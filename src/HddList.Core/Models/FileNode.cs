namespace HddList.Core.Models;

public sealed record FileNode(
    long Key,
    long? ParentKey,
    string Name,
    bool IsDirectory,
    long? SizeBytes,
    bool HasChildren);
