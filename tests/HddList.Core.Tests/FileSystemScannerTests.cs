using HddList.Core.Models;
using HddList.Core.Services;
using Xunit;

namespace HddList.Core.Tests;

public sealed class FileSystemScannerTests
{
    [Fact]
    public void Scan_BuildsStructureAndCountsEntries()
    {
        using var temp = new TemporaryDirectory();
        File.WriteAllBytes(System.IO.Path.Combine(temp.Path, "root.txt"), new byte[4]);
        var child = Directory.CreateDirectory(System.IO.Path.Combine(temp.Path, "child"));
        File.WriteAllBytes(System.IO.Path.Combine(child.FullName, "data.bin"), new byte[3]);
        Directory.CreateDirectory(System.IO.Path.Combine(temp.Path, "empty"));
        var session = new RecordingScanSession();

        var result = new FileSystemScanner().Scan(temp.Path, session);

        Assert.Equal(2, result.FileCount);
        Assert.Equal(3, result.DirectoryCount);
        Assert.Equal(0, result.ErrorCount);
        Assert.Empty(result.Errors);
        var root = Assert.Single(session.Nodes, node => node.ParentKey is null);
        Assert.Equal(0, root.Key);
        Assert.True(root.IsDirectory);
        var rootFile = Assert.Single(session.Nodes, node => node.Name == "root.txt");
        Assert.Equal(root.Key, rootFile.ParentKey);
        Assert.Equal(4, rootFile.SizeBytes);
        var childNode = Assert.Single(session.Nodes, node => node.Name == "child");
        var nestedFile = Assert.Single(session.Nodes, node => node.Name == "data.bin");
        Assert.Equal(childNode.Key, nestedFile.ParentKey);
        Assert.Equal(3, nestedFile.SizeBytes);
        Assert.Contains(session.Nodes, node => node.Name == "empty" && node.IsDirectory);
    }

    [Fact]
    public void Scan_HonorsCancellation()
    {
        using var temp = new TemporaryDirectory();
        using var cts = new CancellationTokenSource();
        cts.Cancel();
        var session = new RecordingScanSession();

        Assert.ThrowsAny<OperationCanceledException>(() =>
            new FileSystemScanner().Scan(temp.Path, session, cancellationToken: cts.Token));
    }

    private sealed class RecordingScanSession : IStructureScanSession
    {
        public List<ScannedNode> Nodes { get; } = new();

        public void AddNode(ScannedNode node) => Nodes.Add(node);

        public void Complete(DateTimeOffset scannedAtUtc)
        {
        }

        public void Dispose()
        {
        }
    }
}
