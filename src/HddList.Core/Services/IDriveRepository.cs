using HddList.Core.Models;

namespace HddList.Core.Services;

public interface IDriveRepository
{
    Task InitializeAsync(CancellationToken cancellationToken = default);
    Task<IReadOnlyList<DriveSummary>> GetDrivesAsync(CancellationToken cancellationToken = default);
    Task<IReadOnlyList<DriveHistoryEntry>> GetHistoryAsync(
        string driveId,
        int limit = 50,
        CancellationToken cancellationToken = default);
    Task<IReadOnlyList<FileNode>> GetRootNodesAsync(
        string driveId,
        CancellationToken cancellationToken = default);
    Task<StructurePage> GetChildrenAsync(
        string driveId,
        long parentKey,
        int offset,
        int limit = 500,
        CancellationToken cancellationToken = default);
    Task SaveDetectionAsync(
        DetectedDrive drive,
        DateTimeOffset seenAtUtc,
        CancellationToken cancellationToken = default);
    IStructureScanSession BeginStructureScan(string driveId);
}
