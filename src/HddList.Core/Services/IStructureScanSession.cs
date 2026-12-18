using HddList.Core.Models;

namespace HddList.Core.Services;

public interface IStructureScanSession : IDisposable
{
    void AddNode(ScannedNode node);
    void Complete(DateTimeOffset scannedAtUtc);
}
