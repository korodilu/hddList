using System.Collections.ObjectModel;
using HddList.Core.Models;

namespace HddList.App.ViewModels;

public sealed class StructureNodeViewModel : ViewModelBase
{
    private readonly Func<StructureNodeViewModel, Task>? _expand;
    private bool _isExpanded;
    private bool _isLoading;

    public StructureNodeViewModel(
        FileNode node,
        string driveId,
        Func<StructureNodeViewModel, Task> expand)
    {
        Node = node;
        DriveId = driveId;
        Name = node.Name;
        _expand = expand;
        if (node.HasChildren)
        {
            Children.Add(CreatePlaceholder(driveId, "Se încarcă..."));
        }
    }

    private StructureNodeViewModel(
        string driveId,
        string name,
        bool isPlaceholder,
        bool isLoadMore,
        AsyncCommand? loadMoreCommand)
    {
        DriveId = driveId;
        Name = name;
        IsPlaceholder = isPlaceholder;
        IsLoadMore = isLoadMore;
        LoadMoreCommand = loadMoreCommand;
    }

    public FileNode? Node { get; }
    public string DriveId { get; }
    public string Name { get; }
    public long? SizeBytes => Node?.SizeBytes;
    public bool IsDirectory => Node?.IsDirectory ?? false;
    public bool IsPlaceholder { get; }
    public bool IsLoadMore { get; }
    public AsyncCommand? LoadMoreCommand { get; }
    public ObservableCollection<StructureNodeViewModel> Children { get; } = new();
    public bool IsLoaded { get; set; }
    public int Offset { get; set; }
    public bool HasMore { get; set; }

    public bool IsExpanded
    {
        get => _isExpanded;
        set
        {
            if (SetProperty(ref _isExpanded, value)
                && value
                && Node?.IsDirectory == true
                && !IsLoaded
                && !IsLoading)
            {
                _ = _expand?.Invoke(this);
            }
        }
    }

    public bool IsLoading
    {
        get => _isLoading;
        set => SetProperty(ref _isLoading, value);
    }

    public static StructureNodeViewModel CreatePlaceholder(string driveId, string text) =>
        new(driveId, text, true, false, null);

    public static StructureNodeViewModel CreateLoadMore(
        string driveId,
        AsyncCommand loadMoreCommand) =>
        new(driveId, string.Empty, false, true, loadMoreCommand);
}
