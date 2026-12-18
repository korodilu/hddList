using HddList.Core.Models;

namespace HddList.Core.Services;

public interface IFileSystemScanner
{
    ScanResult Scan(
        string rootPath,
        IStructureScanSession session,
        IProgress<ScanProgress>? progress = null,
        CancellationToken cancellationToken = default);
}
