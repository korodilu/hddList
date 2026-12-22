using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Interop;
using HddList.App.ViewModels;

namespace HddList.App;

public partial class MainWindow : Window
{
    private const int WmDeviceChange = 0x0219;
    private const int DbtDeviceArrival = 0x8000;
    private const int DbtDeviceRemoveComplete = 0x8004;
    private const int DbtDevTypVolume = 0x00000002;
    private readonly MainViewModel _viewModel;
    private HwndSource? _source;

    public MainWindow(MainViewModel viewModel)
    {
        _viewModel = viewModel;
        DataContext = viewModel;
        InitializeComponent();
        SourceInitialized += OnSourceInitialized;
        Closed += OnClosed;
    }

    private void OnSourceInitialized(object? sender, EventArgs e)
    {
        _source = HwndSource.FromHwnd(new WindowInteropHelper(this).Handle);
        _source?.AddHook(WndProc);
    }

    private IntPtr WndProc(IntPtr hwnd, int msg, IntPtr wParam, IntPtr lParam, ref bool handled)
    {
        if (msg == WmDeviceChange
            && (wParam.ToInt32() == DbtDeviceArrival || wParam.ToInt32() == DbtDeviceRemoveComplete)
            && lParam != IntPtr.Zero
            && Marshal.ReadInt32(lParam, 4) == DbtDevTypVolume)
        {
            _viewModel.RequestRefresh();
        }

        return IntPtr.Zero;
    }

    private void OnClosed(object? sender, EventArgs e)
    {
        if (_source is not null)
        {
            _source.RemoveHook(WndProc);
        }

        _viewModel.Dispose();
    }
}
