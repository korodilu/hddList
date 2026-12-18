using System.Collections.ObjectModel;
using HddList.Core.Models;
using HddList.Core.Services;

namespace HddList.App.ViewModels;

public sealed class MainViewModel : ViewModelBase, IDisposable
{
    private const int StructurePageSize = 500;
    private readonly IDriveRepository _repository;
    private readonly IUsbDriveDetector _detector;
    private readonly IFileSystemScanner _scanner;
    private readonly Dictionary<string, CancellationTokenSource> _scanCts =
        new(StringComparer.OrdinalIgnoreCase);
    private readonly SemaphoreSlim _refreshGate = new(1, 1);
    private readonly SemaphoreSlim _scanGate = new(1, 1);
    private CancellationTokenSource? _refreshDebounceCts;
    private HashSet<string> _connectedIds = new(StringComparer.OrdinalIgnoreCase);
    private DriveListItem? _selectedDrive;
    private string _statusText = "Pregătit";
    private string _structureSummary = "Selectează un disk pentru a vedea structura salvată.";
    private bool _isRefreshing;
    private int _detailsVersion;
    private bool _isDisposed;

    public MainViewModel(
        IDriveRepository repository,
        IUsbDriveDetector detector,
        IFileSystemScanner scanner)
    {
        _repository = repository;
        _detector = detector;
        _scanner = scanner;
        RefreshCommand = new AsyncCommand(RefreshAsync);
        ScanCommand = new AsyncCommand(
            ScanSelectedAsync,
            () => SelectedDrive is { IsConnected: true, IsScanning: false });
        RefreshCommand.Error += HandleError;
        ScanCommand.Error += HandleError;
    }

    public ObservableCollection<DriveListItem> Drives { get; } = new();
    public ObservableCollection<DriveHistoryEntry> History { get; } = new();
    public ObservableCollection<StructureNodeViewModel> StructureRoots { get; } = new();
    public AsyncCommand RefreshCommand { get; }
    public AsyncCommand ScanCommand { get; }

    public DriveListItem? SelectedDrive
    {
        get => _selectedDrive;
        set
        {
            if (SetProperty(ref _selectedDrive, value))
            {
                ScanCommand.RaiseCanExecuteChanged();
                _ = LoadSelectedDriveAsync();
            }
        }
    }

    public string StatusText
    {
        get => _statusText;
        private set => SetProperty(ref _statusText, value);
    }

    public string StructureSummary
    {
        get => _structureSummary;
        private set => SetProperty(ref _structureSummary, value);
    }

    public bool IsRefreshing
    {
        get => _isRefreshing;
        private set => SetProperty(ref _isRefreshing, value);
    }

    public Task InitializeAsync() => RefreshAsync();

    public void RequestRefresh()
    {
        if (_isDisposed)
        {
            return;
        }

        _refreshDebounceCts?.Cancel();
        var cts = new CancellationTokenSource();
        _refreshDebounceCts = cts;
        _ = RefreshAfterDelayAsync(cts);
    }

    public void Dispose()
    {
        _isDisposed = true;
        _refreshDebounceCts?.Cancel();
        foreach (var cts in _scanCts.Values)
        {
            cts.Cancel();
        }
    }

    private async Task RefreshAfterDelayAsync(CancellationTokenSource cts)
    {
        try
        {
            await Task.Delay(TimeSpan.FromSeconds(2), cts.Token);
            await RefreshAsync();
        }
        catch (OperationCanceledException)
        {
        }
        catch (Exception exception)
        {
            HandleError(exception);
        }
        finally
        {
            if (ReferenceEquals(_refreshDebounceCts, cts))
            {
                _refreshDebounceCts = null;
            }

            cts.Dispose();
        }
    }

    private async Task RefreshAsync()
    {
        await _refreshGate.WaitAsync();
        try
        {
            if (_isDisposed)
            {
                return;
            }

            IsRefreshing = true;
            StatusText = "Se detectează diskurile USB...";
            var detected = await _detector.DetectAsync();
            var previous = await _repository.GetDrivesAsync();
            var needsInitialScan = previous
                .Where(drive => !drive.HasStructure)
                .Select(drive => drive.Id)
                .ToHashSet(StringComparer.OrdinalIgnoreCase);
            foreach (var drive in detected.Where(drive => !previous.Any(known => known.Id == drive.Id)))
            {
                needsInitialScan.Add(drive.Id);
            }

            _connectedIds = detected
                .Select(drive => drive.Id)
                .ToHashSet(StringComparer.OrdinalIgnoreCase);
            foreach (var pair in _scanCts.Where(pair => !_connectedIds.Contains(pair.Key)).ToList())
            {
                pair.Value.Cancel();
            }

            var seenAt = DateTimeOffset.UtcNow;
            foreach (var drive in detected)
            {
                await _repository.SaveDetectionAsync(drive, seenAt);
            }

            await LoadDrivesAsync();
            if (SelectedDrive is not null)
            {
                await LoadSelectedDriveAsync();
            }

            StatusText = detected.Count == 0
                ? "Niciun disk USB conectat. Datele salvate rămân disponibile."
                : $"{detected.Count} diskuri USB conectate. Datele au fost actualizate.";

            foreach (var drive in detected)
            {
                if (needsInitialScan.Contains(drive.Id) && !_scanCts.ContainsKey(drive.Id))
                {
                    _ = ScanDriveAsync(drive.Id, drive.DriveLetter);
                }
            }
        }
        catch (Exception exception)
        {
            HandleError(exception);
        }
        finally
        {
            IsRefreshing = false;
            _refreshGate.Release();
        }
    }

    private async Task LoadDrivesAsync()
    {
        var summaries = await _repository.GetDrivesAsync();
        var summaryIds = summaries.Select(drive => drive.Id).ToHashSet(StringComparer.OrdinalIgnoreCase);
        for (var index = Drives.Count - 1; index >= 0; index--)
        {
            if (!summaryIds.Contains(Drives[index].Id))
            {
                Drives.RemoveAt(index);
            }
        }

        foreach (var summary in summaries)
        {
            var isConnected = _connectedIds.Contains(summary.Id);
            var existing = Drives.FirstOrDefault(drive => drive.Id == summary.Id);
            if (existing is null)
            {
                Drives.Add(new DriveListItem(summary, isConnected));
            }
            else
            {
                existing.UpdateSummary(summary, isConnected);
            }
        }

        var ordered = summaries
            .OrderByDescending(drive => _connectedIds.Contains(drive.Id))
            .ThenByDescending(drive => drive.LastSeenUtc)
            .ToList();
        for (var index = 0; index < ordered.Count; index++)
        {
            var item = Drives.First(drive => drive.Id == ordered[index].Id);
            var currentIndex = Drives.IndexOf(item);
            if (currentIndex != index)
            {
                Drives.Move(currentIndex, index);
            }
        }

        ScanCommand.RaiseCanExecuteChanged();
    }

    private Task ScanSelectedAsync()
    {
        return SelectedDrive is { IsConnected: true } selected
            ? ScanDriveAsync(selected.Id, selected.Summary.DriveLetter)
            : Task.CompletedTask;
    }

    private async Task ScanDriveAsync(string driveId, string rootPath)
    {
        if (_isDisposed || _scanCts.ContainsKey(driveId))
        {
            return;
        }

        var cts = new CancellationTokenSource();
        _scanCts.Add(driveId, cts);
        var item = Drives.FirstOrDefault(drive => drive.Id == driveId);
        if (item is not null)
        {
            item.IsScanning = true;
            item.ScanStatus = "În așteptare...";
        }

        ScanCommand.RaiseCanExecuteChanged();
        var gateHeld = false;
        try
        {
            await _scanGate.WaitAsync(cts.Token);
            gateHeld = true;
            if (item is not null)
            {
                item.ScanStatus = "Se scanează...";
            }

            var progress = new Progress<ScanProgress>(value =>
            {
                if (item is not null && item.IsScanning)
                {
                    item.ScanStatus = $"{value.FileCount} fișiere, {value.DirectoryCount} directoare";
                }
            });
            var result = await Task.Run(
                () => ScanInBackground(driveId, rootPath, progress, cts.Token),
                CancellationToken.None);
            await LoadDrivesAsync();
            if (SelectedDrive?.Id == driveId)
            {
                await LoadSelectedDriveAsync();
            }

            if (item is not null)
            {
                item.ScanStatus = result.ErrorCount == 0
                    ? "Structură actualizată"
                    : $"Structură actualizată, {result.ErrorCount} erori";
            }

            StatusText = $"Scanare finalizată: {result.FileCount} fișiere, " +
                $"{result.DirectoryCount} directoare, {result.ErrorCount} erori.";
        }
        catch (OperationCanceledException)
        {
            if (item is not null)
            {
                item.ScanStatus = "Scanare anulată";
            }
        }
        catch (Exception exception)
        {
            if (item is not null)
            {
                item.ScanStatus = "Eroare la scanare";
            }

            HandleError(exception);
        }
        finally
        {
            if (gateHeld)
            {
                _scanGate.Release();
            }

            _scanCts.Remove(driveId);
            cts.Dispose();
            if (item is not null)
            {
                item.IsScanning = false;
            }

            ScanCommand.RaiseCanExecuteChanged();
        }
    }

    private ScanResult ScanInBackground(
        string driveId,
        string rootPath,
        IProgress<ScanProgress> progress,
        CancellationToken cancellationToken)
    {
        var previousPriority = Thread.CurrentThread.Priority;
        try
        {
            Thread.CurrentThread.Priority = ThreadPriority.BelowNormal;
            using var session = _repository.BeginStructureScan(driveId);
            var result = _scanner.Scan(rootPath, session, progress, cancellationToken);
            cancellationToken.ThrowIfCancellationRequested();
            session.Complete(DateTimeOffset.UtcNow);
            return result;
        }
        finally
        {
            Thread.CurrentThread.Priority = previousPriority;
        }
    }

    private async Task LoadSelectedDriveAsync()
    {
        var version = ++_detailsVersion;
        var selected = SelectedDrive;
        StructureRoots.Clear();
        History.Clear();
        if (selected is null)
        {
            StructureSummary = "Selectează un disk pentru a vedea structura salvată.";
            return;
        }

        StructureSummary = "Se încarcă datele salvate...";
        try
        {
            var roots = await _repository.GetRootNodesAsync(selected.Id);
            var history = await _repository.GetHistoryAsync(selected.Id);
            if (version != _detailsVersion)
            {
                return;
            }

            foreach (var node in roots)
            {
                StructureRoots.Add(CreateNode(node, selected.Id));
            }

            foreach (var entry in history)
            {
                History.Add(entry);
            }

            StructureSummary = roots.Count == 0
                ? "Nu există o structură salvată. Conectează discul și apasă „Actualizează structura”."
                : "Extinde directoarele pentru încărcare la cerere, în pagini de 500 de elemente.";
        }
        catch (Exception exception)
        {
            if (version == _detailsVersion)
            {
                StructureSummary = "Datele salvate nu au putut fi încărcate.";
                HandleError(exception);
            }
        }
    }

    private StructureNodeViewModel CreateNode(FileNode node, string driveId) =>
        new(node, driveId, LoadChildrenAsync);

    private async Task LoadChildrenAsync(StructureNodeViewModel parent)
    {
        var node = parent.Node;
        if (node is null || parent.IsLoading || parent.IsLoaded)
        {
            return;
        }

        var version = _detailsVersion;
        parent.IsLoading = true;
        try
        {
            var page = await _repository.GetChildrenAsync(
                parent.DriveId,
                node.Key,
                0,
                StructurePageSize);
            if (!IsCurrentStructure(parent.DriveId, version))
            {
                return;
            }

            parent.Children.Clear();
            AddPage(parent, page);
            parent.IsLoaded = true;
        }
        catch (Exception exception)
        {
            HandleError(exception);
        }
        finally
        {
            parent.IsLoading = false;
        }
    }

    private async Task LoadMoreAsync(StructureNodeViewModel parent)
    {
        var node = parent.Node;
        if (node is null || parent.IsLoading)
        {
            return;
        }

        var version = _detailsVersion;
        parent.IsLoading = true;
        try
        {
            var page = await _repository.GetChildrenAsync(
                parent.DriveId,
                node.Key,
                parent.Offset,
                StructurePageSize);
            if (!IsCurrentStructure(parent.DriveId, version))
            {
                return;
            }

            var loadMore = parent.Children.FirstOrDefault(child => child.IsLoadMore);
            if (loadMore is not null)
            {
                parent.Children.Remove(loadMore);
            }

            AddPage(parent, page);
        }
        catch (Exception exception)
        {
            HandleError(exception);
        }
        finally
        {
            parent.IsLoading = false;
        }
    }

    private void AddPage(StructureNodeViewModel parent, StructurePage page)
    {
        foreach (var node in page.Nodes)
        {
            parent.Children.Add(CreateNode(node, parent.DriveId));
        }

        parent.Offset += page.Nodes.Count;
        parent.HasMore = page.HasMore;
        if (page.HasMore)
        {
            var command = new AsyncCommand(() => LoadMoreAsync(parent));
            command.Error += HandleError;
            parent.Children.Add(StructureNodeViewModel.CreateLoadMore(parent.DriveId, command));
        }
    }

    private bool IsCurrentStructure(string driveId, int version) =>
        version == _detailsVersion
        && string.Equals(SelectedDrive?.Id, driveId, StringComparison.OrdinalIgnoreCase);

    private void HandleError(Exception exception) => StatusText = exception.Message;
}
