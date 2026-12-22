using HddList.Core.Models;
using HddList.Core.Services;
using Microsoft.Data.Sqlite;
using Xunit;

namespace HddList.Core.Tests;

public sealed class SqliteDriveRepositoryTests : IDisposable
{
    private static readonly DateTimeOffset FirstSeen = new(2025, 1, 2, 3, 4, 5, TimeSpan.Zero);
    private readonly TemporaryDirectory _temp = new();
    private readonly SqliteDriveRepository _repository;

    public SqliteDriveRepositoryTests()
    {
        _repository = new SqliteDriveRepository(System.IO.Path.Combine(_temp.Path, "data", "hddlist.db"));
    }

    [Fact]
    public async Task DetectionAndStructure_ArePersisted()
    {
        await _repository.InitializeAsync();
        await _repository.InitializeAsync();
        var drive = CreateDrive();
        await _repository.SaveDetectionAsync(drive, FirstSeen);
        CompleteScan(
            drive.Id,
            FirstSeen.AddMinutes(5),
            new ScannedNode(0, null, "E:\\", true, null),
            new ScannedNode(1, 0, "root.txt", false, 4),
            new ScannedNode(2, 0, "child", true, null),
            new ScannedNode(3, 2, "data.bin", false, 3));

        var roots = await _repository.GetRootNodesAsync(drive.Id);
        var root = Assert.Single(roots);
        Assert.True(root.HasChildren);
        var children = await _repository.GetChildrenAsync(drive.Id, root.Key, 0, 10);
        Assert.Equal(2, children.Nodes.Count);
        Assert.False(children.HasMore);
        Assert.Equal("child", children.Nodes[0].Name);
        Assert.True(children.Nodes[0].HasChildren);
        var nested = await _repository.GetChildrenAsync(drive.Id, children.Nodes[0].Key, 0, 10);
        Assert.Equal("data.bin", Assert.Single(nested.Nodes).Name);

        var later = FirstSeen.AddHours(1);
        await _repository.SaveDetectionAsync(
            drive with { DriveLetter = "F:\\", FreeBytes = 400 },
            later);

        var summary = Assert.Single(await _repository.GetDrivesAsync());
        Assert.Equal("F:\\", summary.DriveLetter);
        Assert.Equal(600, summary.UsedBytes);
        Assert.Equal(400, summary.FreeBytes);
        Assert.Equal(FirstSeen, summary.FirstSeenUtc);
        Assert.Equal(later, summary.LastSeenUtc);
        Assert.Equal(FirstSeen.AddMinutes(5), summary.LastScanUtc);
        Assert.True(summary.HasStructure);
        Assert.Single(await _repository.GetRootNodesAsync(drive.Id));
        var history = await _repository.GetHistoryAsync(drive.Id);
        Assert.Equal(2, history.Count);
        Assert.Equal(600, history[0].UsedBytes);
        Assert.Equal(250, history[1].UsedBytes);
    }

    [Fact]
    public async Task IncompleteScan_PreservesPreviousStructure()
    {
        await _repository.InitializeAsync();
        var drive = CreateDrive();
        await _repository.SaveDetectionAsync(drive, FirstSeen);
        var scannedAt = FirstSeen.AddMinutes(5);
        CompleteScan(
            drive.Id,
            scannedAt,
            new ScannedNode(0, null, "E:\\", true, null),
            new ScannedNode(1, 0, "old.txt", false, 10));

        using (var session = _repository.BeginStructureScan(drive.Id))
        {
            session.AddNode(new ScannedNode(0, null, "E:\\", true, null));
            for (var index = 1; index <= 505; index++)
            {
                session.AddNode(new ScannedNode(index, 0, $"new-{index:0000}.txt", false, index));
            }
        }

        var root = Assert.Single(await _repository.GetRootNodesAsync(drive.Id));
        var children = await _repository.GetChildrenAsync(drive.Id, root.Key, 0, 10);
        Assert.Equal("old.txt", Assert.Single(children.Nodes).Name);
        var summary = Assert.Single(await _repository.GetDrivesAsync());
        Assert.Equal(scannedAt, summary.LastScanUtc);
    }

    [Fact]
    public async Task Children_ArePagedAcrossScanBatches()
    {
        await _repository.InitializeAsync();
        var drive = CreateDrive();
        await _repository.SaveDetectionAsync(drive, FirstSeen);
        using (var session = _repository.BeginStructureScan(drive.Id))
        {
            session.AddNode(new ScannedNode(0, null, "E:\\", true, null));
            for (var index = 1; index <= 1205; index++)
            {
                session.AddNode(new ScannedNode(index, 0, $"file-{index:0000}.txt", false, index));
            }

            session.Complete(FirstSeen.AddMinutes(5));
        }

        var first = await _repository.GetChildrenAsync(drive.Id, 0, 0, 500);
        var second = await _repository.GetChildrenAsync(drive.Id, 0, 500, 500);
        var third = await _repository.GetChildrenAsync(drive.Id, 0, 1000, 500);

        Assert.Equal(500, first.Nodes.Count);
        Assert.True(first.HasMore);
        Assert.Equal(500, second.Nodes.Count);
        Assert.True(second.HasMore);
        Assert.Equal(205, third.Nodes.Count);
        Assert.False(third.HasMore);
        Assert.Equal(1205, first.Nodes.Concat(second.Nodes).Concat(third.Nodes).Select(node => node.Key).Distinct().Count());
    }

    public void Dispose()
    {
        SqliteConnection.ClearAllPools();
        _temp.Dispose();
    }

    private static DetectedDrive CreateDrive() => new(
        "volume:1234-ABCD",
        "E:\\",
        "Backup",
        "USB HDD",
        "DISK-SN",
        "NTFS",
        1000,
        750);

    private void CompleteScan(
        string driveId,
        DateTimeOffset scannedAt,
        params ScannedNode[] nodes)
    {
        using var session = _repository.BeginStructureScan(driveId);
        foreach (var node in nodes)
        {
            session.AddNode(node);
        }

        session.Complete(scannedAt);
    }
}
