using System.IO;
using System.Windows;
using HddList.App.Services;
using HddList.App.ViewModels;
using HddList.Core.Services;

namespace HddList.App;

public partial class App : Application
{
    protected override async void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        try
        {
            var localData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            var databasePath = Path.Combine(localData, "HddList", "hddlist.db");
            var repository = new SqliteDriveRepository(databasePath);
            await repository.InitializeAsync();
            var viewModel = new MainViewModel(
                repository,
                new WindowsUsbDriveDetector(),
                new FileSystemScanner());
            var window = new MainWindow(viewModel);
            MainWindow = window;
            window.Show();
            await viewModel.InitializeAsync();
        }
        catch (Exception exception)
        {
            MessageBox.Show(
                $"Aplicația nu a putut porni: {exception.Message}",
                "hddList",
                MessageBoxButton.OK,
                MessageBoxImage.Error);
            Shutdown(-1);
        }
    }
}
