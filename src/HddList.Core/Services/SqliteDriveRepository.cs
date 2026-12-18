using HddList.Core.Models;
using Microsoft.Data.Sqlite;

namespace HddList.Core.Services;

public sealed class SqliteDriveRepository : IDriveRepository
{
    private const int ScanBatchSize = 500;
    private readonly string _connectionString;

    public SqliteDriveRepository(string databasePath)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(databasePath);
        var fullPath = Path.GetFullPath(databasePath);
        Directory.CreateDirectory(Path.GetDirectoryName(fullPath)!);
        _connectionString = new SqliteConnectionStringBuilder
        {
            DataSource = fullPath,
            Mode = SqliteOpenMode.ReadWriteCreate,
            Cache = SqliteCacheMode.Shared
        }.ToString() ?? string.Empty;
    }

    public async Task InitializeAsync(CancellationToken cancellationToken = default)
    {
        await using var connection = await OpenConnectionAsync(cancellationToken);
        using var command = connection.CreateCommand();
        command.CommandText = """
            PRAGMA journal_mode=WAL;

            CREATE TABLE IF NOT EXISTS drives (
                id TEXT PRIMARY KEY,
                model TEXT NOT NULL,
                serial_number TEXT NOT NULL,
                drive_letter TEXT NOT NULL,
                volume_label TEXT NOT NULL,
                file_system TEXT NOT NULL,
                total_bytes INTEGER NOT NULL,
                used_bytes INTEGER NOT NULL,
                first_seen_ticks INTEGER NOT NULL,
                last_seen_ticks INTEGER NOT NULL,
                last_scan_ticks INTEGER NULL
            );

            CREATE TABLE IF NOT EXISTS drive_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                drive_id TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
                seen_at_ticks INTEGER NOT NULL,
                drive_letter TEXT NOT NULL,
                volume_label TEXT NOT NULL,
                total_bytes INTEGER NOT NULL,
                used_bytes INTEGER NOT NULL
            );

            CREATE INDEX IF NOT EXISTS ix_drive_history_drive
                ON drive_history(drive_id, seen_at_ticks DESC);

            CREATE TABLE IF NOT EXISTS file_nodes (
                drive_id TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
                node_key INTEGER NOT NULL,
                parent_key INTEGER NULL,
                name TEXT NOT NULL,
                is_directory INTEGER NOT NULL,
                size_bytes INTEGER NULL,
                PRIMARY KEY (drive_id, node_key)
            );

            CREATE INDEX IF NOT EXISTS ix_file_nodes_parent
                ON file_nodes(drive_id, parent_key);

            CREATE TABLE IF NOT EXISTS file_nodes_staging (
                drive_id TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
                node_key INTEGER NOT NULL,
                parent_key INTEGER NULL,
                name TEXT NOT NULL,
                is_directory INTEGER NOT NULL,
                size_bytes INTEGER NULL,
                PRIMARY KEY (drive_id, node_key)
            );

            DELETE FROM file_nodes_staging;
            """;
        await command.ExecuteNonQueryAsync(cancellationToken);
    }

    public async Task<IReadOnlyList<DriveSummary>> GetDrivesAsync(
        CancellationToken cancellationToken = default)
    {
        await using var connection = await OpenConnectionAsync(cancellationToken);
        using var command = connection.CreateCommand();
        command.CommandText = """
            SELECT id, model, serial_number, drive_letter, volume_label, file_system,
                   total_bytes, used_bytes, first_seen_ticks, last_seen_ticks, last_scan_ticks
            FROM drives
            ORDER BY last_seen_ticks DESC, model, id;
            """;

        var drives = new List<DriveSummary>();
        await using var reader = await command.ExecuteReaderAsync(cancellationToken);
        while (await reader.ReadAsync(cancellationToken))
        {
            drives.Add(MapSummary(reader));
        }

        return drives;
    }

    public async Task<IReadOnlyList<DriveHistoryEntry>> GetHistoryAsync(
        string driveId,
        int limit = 50,
        CancellationToken cancellationToken = default)
    {
        await using var connection = await OpenConnectionAsync(cancellationToken);
        using var command = connection.CreateCommand();
        command.CommandText = """
            SELECT id, drive_id, seen_at_ticks, drive_letter, volume_label, total_bytes, used_bytes
            FROM drive_history
            WHERE drive_id = $driveId
            ORDER BY seen_at_ticks DESC, id DESC
            LIMIT $limit;
            """;
        command.Parameters.AddWithValue("$driveId", driveId);
        command.Parameters.AddWithValue("$limit", Math.Clamp(limit, 1, 500));

        var history = new List<DriveHistoryEntry>();
        await using var reader = await command.ExecuteReaderAsync(cancellationToken);
        while (await reader.ReadAsync(cancellationToken))
        {
            history.Add(new DriveHistoryEntry(
                reader.GetInt64(0),
                reader.GetString(1),
                FromTicks(reader.GetInt64(2)),
                reader.GetString(3),
                reader.GetString(4),
                reader.GetInt64(5),
                reader.GetInt64(6)));
        }

        return history;
    }

    public async Task<IReadOnlyList<FileNode>> GetRootNodesAsync(
        string driveId,
        CancellationToken cancellationToken = default)
    {
        await using var connection = await OpenConnectionAsync(cancellationToken);
        using var command = connection.CreateCommand();
        command.CommandText = NodeSelectSql + " " + """
            WHERE n.drive_id = $driveId AND n.parent_key IS NULL
            ORDER BY n.node_key;
            """;
        command.Parameters.AddWithValue("$driveId", driveId);

        var nodes = new List<FileNode>();
        await using var reader = await command.ExecuteReaderAsync(cancellationToken);
        while (await reader.ReadAsync(cancellationToken))
        {
            nodes.Add(MapNode(reader));
        }

        return nodes;
    }

    public async Task<StructurePage> GetChildrenAsync(
        string driveId,
        long parentKey,
        int offset,
        int limit = 500,
        CancellationToken cancellationToken = default)
    {
        ArgumentOutOfRangeException.ThrowIfNegative(offset);
        limit = Math.Clamp(limit, 1, 1000);

        await using var connection = await OpenConnectionAsync(cancellationToken);
        using var command = connection.CreateCommand();
        command.CommandText = NodeSelectSql + " " + """
            WHERE n.drive_id = $driveId AND n.parent_key = $parentKey
            ORDER BY n.is_directory DESC, n.name COLLATE NOCASE, n.node_key
            LIMIT $limit OFFSET $offset;
            """;
        command.Parameters.AddWithValue("$driveId", driveId);
        command.Parameters.AddWithValue("$parentKey", parentKey);
        command.Parameters.AddWithValue("$limit", limit + 1);
        command.Parameters.AddWithValue("$offset", offset);

        var nodes = new List<FileNode>(limit);
        await using var reader = await command.ExecuteReaderAsync(cancellationToken);
        while (await reader.ReadAsync(cancellationToken))
        {
            nodes.Add(MapNode(reader));
        }

        var hasMore = nodes.Count > limit;
        if (hasMore)
        {
            nodes.RemoveAt(nodes.Count - 1);
        }

        return new StructurePage(nodes, hasMore);
    }

    public async Task SaveDetectionAsync(
        DetectedDrive drive,
        DateTimeOffset seenAtUtc,
        CancellationToken cancellationToken = default)
    {
        ArgumentNullException.ThrowIfNull(drive);
        await using var connection = await OpenConnectionAsync(cancellationToken);
        using var transaction = connection.BeginTransaction();

        using (var command = connection.CreateCommand())
        {
            command.Transaction = transaction;
            command.CommandText = """
                INSERT INTO drives (
                    id, model, serial_number, drive_letter, volume_label, file_system,
                    total_bytes, used_bytes, first_seen_ticks, last_seen_ticks)
                VALUES (
                    $id, $model, $serialNumber, $driveLetter, $volumeLabel, $fileSystem,
                    $totalBytes, $usedBytes, $firstSeen, $lastSeen)
                ON CONFLICT(id) DO UPDATE SET
                    model = excluded.model,
                    serial_number = excluded.serial_number,
                    drive_letter = excluded.drive_letter,
                    volume_label = excluded.volume_label,
                    file_system = excluded.file_system,
                    total_bytes = excluded.total_bytes,
                    used_bytes = excluded.used_bytes,
                    last_seen_ticks = excluded.last_seen_ticks;
                """;
            command.Parameters.AddWithValue("$id", drive.Id);
            command.Parameters.AddWithValue("$model", drive.Model);
            command.Parameters.AddWithValue("$serialNumber", drive.SerialNumber);
            command.Parameters.AddWithValue("$driveLetter", drive.DriveLetter);
            command.Parameters.AddWithValue("$volumeLabel", drive.VolumeLabel);
            command.Parameters.AddWithValue("$fileSystem", drive.FileSystem);
            command.Parameters.AddWithValue("$totalBytes", drive.TotalBytes);
            command.Parameters.AddWithValue("$usedBytes", drive.UsedBytes);
            command.Parameters.AddWithValue("$firstSeen", ToTicks(seenAtUtc));
            command.Parameters.AddWithValue("$lastSeen", ToTicks(seenAtUtc));
            await command.ExecuteNonQueryAsync(cancellationToken);
        }

        using (var command = connection.CreateCommand())
        {
            command.Transaction = transaction;
            command.CommandText = """
                INSERT INTO drive_history (
                    drive_id, seen_at_ticks, drive_letter, volume_label, total_bytes, used_bytes)
                VALUES ($driveId, $seenAt, $driveLetter, $volumeLabel, $totalBytes, $usedBytes);
                """;
            command.Parameters.AddWithValue("$driveId", drive.Id);
            command.Parameters.AddWithValue("$seenAt", ToTicks(seenAtUtc));
            command.Parameters.AddWithValue("$driveLetter", drive.DriveLetter);
            command.Parameters.AddWithValue("$volumeLabel", drive.VolumeLabel);
            command.Parameters.AddWithValue("$totalBytes", drive.TotalBytes);
            command.Parameters.AddWithValue("$usedBytes", drive.UsedBytes);
            await command.ExecuteNonQueryAsync(cancellationToken);
        }

        await transaction.CommitAsync(cancellationToken);
    }

    public IStructureScanSession BeginStructureScan(string driveId)
    {
        var connection = OpenConnection();
        try
        {
            using var command = connection.CreateCommand();
            command.CommandText = "DELETE FROM file_nodes_staging WHERE drive_id = $driveId;";
            command.Parameters.AddWithValue("$driveId", driveId);
            command.ExecuteNonQuery();
            return new SqliteStructureScanSession(connection, driveId);
        }
        catch
        {
            connection.Dispose();
            throw;
        }
    }

    private const string NodeSelectSql = """
        SELECT n.node_key, n.parent_key, n.name, n.is_directory, n.size_bytes,
               CASE WHEN EXISTS (
                   SELECT 1 FROM file_nodes child
                   WHERE child.drive_id = n.drive_id AND child.parent_key = n.node_key
               ) THEN 1 ELSE 0 END
        FROM file_nodes n
        """;

    private async Task<SqliteConnection> OpenConnectionAsync(CancellationToken cancellationToken)
    {
        var connection = new SqliteConnection(_connectionString);
        try
        {
            await connection.OpenAsync(cancellationToken);
            ConfigureConnection(connection);
            return connection;
        }
        catch
        {
            await connection.DisposeAsync();
            throw;
        }
    }

    private SqliteConnection OpenConnection()
    {
        var connection = new SqliteConnection(_connectionString);
        try
        {
            connection.Open();
            ConfigureConnection(connection);
            return connection;
        }
        catch
        {
            connection.Dispose();
            throw;
        }
    }

    private static void ConfigureConnection(SqliteConnection connection)
    {
        using var command = connection.CreateCommand();
        command.CommandText = "PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;";
        command.ExecuteNonQuery();
    }

    private static DriveSummary MapSummary(SqliteDataReader reader) => new(
        reader.GetString(0),
        reader.GetString(1),
        reader.GetString(2),
        reader.GetString(3),
        reader.GetString(4),
        reader.GetString(5),
        reader.GetInt64(6),
        reader.GetInt64(7),
        FromTicks(reader.GetInt64(8)),
        FromTicks(reader.GetInt64(9)),
        reader.IsDBNull(10) ? null : FromTicks(reader.GetInt64(10)));

    private static FileNode MapNode(SqliteDataReader reader) => new(
        reader.GetInt64(0),
        reader.IsDBNull(1) ? null : reader.GetInt64(1),
        reader.GetString(2),
        reader.GetInt64(3) != 0,
        reader.IsDBNull(4) ? null : reader.GetInt64(4),
        reader.GetInt64(5) != 0);

    private static long ToTicks(DateTimeOffset value) => value.UtcDateTime.Ticks;

    private static DateTimeOffset FromTicks(long ticks) => new(ticks, TimeSpan.Zero);

    private sealed class SqliteStructureScanSession : IStructureScanSession
    {
        private readonly SqliteConnection _connection;
        private readonly string _driveId;
        private readonly SqliteCommand _insertCommand;
        private SqliteTransaction? _transaction;
        private int _pendingNodes;
        private bool _completed;
        private bool _disposed;

        public SqliteStructureScanSession(SqliteConnection connection, string driveId)
        {
            _connection = connection;
            _driveId = driveId;
            _insertCommand = connection.CreateCommand();
            _insertCommand.CommandText = """
                INSERT INTO file_nodes_staging (
                    drive_id, node_key, parent_key, name, is_directory, size_bytes)
                VALUES ($driveId, $key, $parentKey, $name, $isDirectory, $sizeBytes);
                """;
            _insertCommand.Parameters.AddWithValue("$driveId", driveId);
            _insertCommand.Parameters.AddWithValue("$key", 0L);
            _insertCommand.Parameters.AddWithValue("$parentKey", DBNull.Value);
            _insertCommand.Parameters.AddWithValue("$name", string.Empty);
            _insertCommand.Parameters.AddWithValue("$isDirectory", 0L);
            _insertCommand.Parameters.AddWithValue("$sizeBytes", DBNull.Value);
        }

        public void AddNode(ScannedNode node)
        {
            ObjectDisposedException.ThrowIf(_disposed, this);
            if (_completed)
            {
                throw new InvalidOperationException("Scanarea a fost deja finalizată.");
            }

            _transaction ??= _connection.BeginTransaction();
            _insertCommand.Transaction = _transaction;
            _insertCommand.Parameters["$key"].Value = node.Key;
            _insertCommand.Parameters["$parentKey"].Value = node.ParentKey.HasValue
                ? node.ParentKey.Value
                : DBNull.Value;
            _insertCommand.Parameters["$name"].Value = node.Name;
            _insertCommand.Parameters["$isDirectory"].Value = node.IsDirectory ? 1L : 0L;
            _insertCommand.Parameters["$sizeBytes"].Value = node.SizeBytes.HasValue
                ? node.SizeBytes.Value
                : DBNull.Value;
            _insertCommand.ExecuteNonQuery();
            _pendingNodes++;

            if (_pendingNodes >= ScanBatchSize)
            {
                FlushBatch();
            }
        }

        public void Complete(DateTimeOffset scannedAtUtc)
        {
            ObjectDisposedException.ThrowIf(_disposed, this);
            FlushBatch();

            using var transaction = _connection.BeginTransaction();
            using var command = _connection.CreateCommand();
            command.Transaction = transaction;
            command.CommandText = """
                DELETE FROM file_nodes WHERE drive_id = $driveId;

                INSERT INTO file_nodes (
                    drive_id, node_key, parent_key, name, is_directory, size_bytes)
                SELECT drive_id, node_key, parent_key, name, is_directory, size_bytes
                FROM file_nodes_staging
                WHERE drive_id = $driveId;

                DELETE FROM file_nodes_staging WHERE drive_id = $driveId;

                UPDATE drives SET last_scan_ticks = $scannedAt WHERE id = $driveId;
                """;
            command.Parameters.AddWithValue("$driveId", _driveId);
            command.Parameters.AddWithValue("$scannedAt", ToTicks(scannedAtUtc));
            command.ExecuteNonQuery();
            transaction.Commit();
            _completed = true;
        }

        public void Dispose()
        {
            if (_disposed)
            {
                return;
            }

            try
            {
                if (!_completed)
                {
                    if (_transaction is not null)
                    {
                        _transaction.Rollback();
                        _transaction.Dispose();
                        _transaction = null;
                        _insertCommand.Transaction = null;
                    }

                    using var cleanup = _connection.CreateCommand();
                    cleanup.CommandText = "DELETE FROM file_nodes_staging WHERE drive_id = $driveId;";
                    cleanup.Parameters.AddWithValue("$driveId", _driveId);
                    cleanup.ExecuteNonQuery();
                }
            }
            finally
            {
                _insertCommand.Dispose();
                _transaction?.Dispose();
                _connection.Dispose();
                _disposed = true;
            }
        }

        private void FlushBatch()
        {
            if (_transaction is null)
            {
                return;
            }

            _transaction.Commit();
            _transaction.Dispose();
            _transaction = null;
            _insertCommand.Transaction = null;
            _pendingNodes = 0;
        }
    }
}
