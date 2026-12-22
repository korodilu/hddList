using HddList.Core.Models;

namespace HddList.App.ViewModels;

public sealed class DriveListItem : ViewModelBase
{
    private bool _isConnected;
    private bool _isScanning;
    private string _scanStatus = string.Empty;

    public DriveListItem(DriveSummary summary, bool isConnected)
    {
        Summary = summary;
        _isConnected = isConnected;
    }

    public DriveSummary Summary { get; private set; }
    public string Id => Summary.Id;
    public string DisplayName => string.IsNullOrWhiteSpace(Summary.VolumeLabel)
        ? Summary.DriveLetter
        : $"{Summary.DriveLetter} — {Summary.VolumeLabel}";
    public double UsedPercent => Summary.TotalBytes <= 0
        ? 0
        : Math.Clamp(100d * Summary.UsedBytes / Summary.TotalBytes, 0, 100);
    public string UsedPercentText => $"{UsedPercent:0.0} %";
    public string ConnectionText => IsConnected ? "Conectat" : "Deconectat";

    public bool IsConnected
    {
        get => _isConnected;
        set
        {
            if (SetProperty(ref _isConnected, value))
            {
                OnPropertyChanged(nameof(ConnectionText));
            }
        }
    }

    public bool IsScanning
    {
        get => _isScanning;
        set => SetProperty(ref _isScanning, value);
    }

    public string ScanStatus
    {
        get => _scanStatus;
        set => SetProperty(ref _scanStatus, value);
    }

    public void UpdateSummary(DriveSummary summary, bool isConnected)
    {
        Summary = summary;
        OnPropertyChanged(nameof(Summary));
        OnPropertyChanged(nameof(DisplayName));
        OnPropertyChanged(nameof(UsedPercent));
        OnPropertyChanged(nameof(UsedPercentText));
        IsConnected = isConnected;
    }
}
