using HddList.Core.Models;

namespace HddList.Core.Services;

public sealed class FileSystemScanner : IFileSystemScanner
{
    private const int MaximumStoredErrors = 50;

    public ScanResult Scan(
        string rootPath,
        IStructureScanSession session,
        IProgress<ScanProgress>? progress = null,
        CancellationToken cancellationToken = default)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(rootPath);
        ArgumentNullException.ThrowIfNull(session);
        cancellationToken.ThrowIfCancellationRequested();

        var root = new DirectoryInfo(rootPath);
        if (!root.Exists)
        {
            throw new DirectoryNotFoundException($"Volumul nu este disponibil: {rootPath}");
        }

        var rootName = string.IsNullOrWhiteSpace(root.Name) ? rootPath : root.Name;
        session.AddNode(new ScannedNode(0, null, rootName, true, null));

        var pending = new Stack<(DirectoryInfo Directory, long Key)>();
        pending.Push((root, 0));
        var nextKey = 0L;
        var directoryCount = 1;
        var fileCount = 0;
        var errorCount = 0;
        var errors = new List<string>();
        var processedSinceReport = 0;

        void AddError(string path, Exception exception)
        {
            errorCount++;
            if (errors.Count < MaximumStoredErrors)
            {
                errors.Add($"{path}: {exception.Message}");
            }
        }

        while (pending.Count > 0)
        {
            cancellationToken.ThrowIfCancellationRequested();
            var (directory, parentKey) = pending.Pop();

            try
            {
                foreach (var entry in directory.EnumerateFileSystemInfos())
                {
                    cancellationToken.ThrowIfCancellationRequested();

                    FileAttributes attributes;
                    try
                    {
                        attributes = entry.Attributes;
                    }
                    catch (Exception exception) when (IsFileSystemException(exception))
                    {
                        AddError(entry.FullName, exception);
                        continue;
                    }

                    if ((attributes & FileAttributes.ReparsePoint) != 0)
                    {
                        continue;
                    }

                    var key = checked(++nextKey);
                    if (entry is DirectoryInfo childDirectory)
                    {
                        session.AddNode(new ScannedNode(key, parentKey, entry.Name, true, null));
                        pending.Push((childDirectory, key));
                        directoryCount++;
                    }
                    else if (entry is FileInfo file)
                    {
                        long? length = null;
                        try
                        {
                            length = file.Length;
                        }
                        catch (Exception exception) when (IsFileSystemException(exception))
                        {
                            AddError(file.FullName, exception);
                        }

                        session.AddNode(new ScannedNode(key, parentKey, entry.Name, false, length));
                        fileCount++;
                    }

                    processedSinceReport++;
                    if (processedSinceReport >= 250)
                    {
                        progress?.Report(new ScanProgress(directoryCount, fileCount, directory.FullName));
                        processedSinceReport = 0;
                    }
                }
            }
            catch (Exception exception) when (IsFileSystemException(exception))
            {
                AddError(directory.FullName, exception);
            }
        }

        progress?.Report(new ScanProgress(directoryCount, fileCount, rootPath));
        return new ScanResult(directoryCount, fileCount, errorCount, errors);
    }

    private static bool IsFileSystemException(Exception exception) =>
        exception is UnauthorizedAccessException
            or IOException
            or System.Security.SecurityException
            or NotSupportedException;
}
