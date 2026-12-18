namespace HddList.Core.Models;

public sealed record StructurePage(IReadOnlyList<FileNode> Nodes, bool HasMore);
