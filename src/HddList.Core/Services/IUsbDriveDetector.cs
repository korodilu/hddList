using HddList.Core.Models;

namespace HddList.Core.Services;

public interface IUsbDriveDetector
{
    Task<IReadOnlyList<DetectedDrive>> DetectAsync(CancellationToken cancellationToken = default);
}
