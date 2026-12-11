using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using Microsoft.Data.Sqlite;

namespace Jellyfin.Plugin.ContentTags.Data;

/// <summary>
/// Per-user tags and moments in a plugin-owned SQLite file.
/// Every method is scoped to the given user. Tag names must already be normalized.
/// </summary>
public sealed class ContentTagStore : IDisposable
{
    private const string Schema = """
        PRAGMA journal_mode = WAL;
        CREATE TABLE IF NOT EXISTS tags (
            id INTEGER PRIMARY KEY,
            user_id TEXT NOT NULL,
            name TEXT NOT NULL,
            UNIQUE (user_id, name));
        CREATE TABLE IF NOT EXISTS moments (
            id INTEGER PRIMARY KEY,
            user_id TEXT NOT NULL,
            item_id TEXT NOT NULL,
            position_ticks INTEGER NOT NULL,
            UNIQUE (user_id, item_id, position_ticks));
        CREATE TABLE IF NOT EXISTS moment_tags (
            moment_id INTEGER NOT NULL REFERENCES moments (id) ON DELETE CASCADE,
            tag_id INTEGER NOT NULL REFERENCES tags (id) ON DELETE CASCADE,
            PRIMARY KEY (moment_id, tag_id));
        CREATE INDEX IF NOT EXISTS moment_tags_tag ON moment_tags (tag_id);
        """;

    // Moments with no tags, then tags with no moments, are removed after every delete.
    private const string DeleteOrphans = """
        DELETE FROM moments WHERE user_id = $u AND id NOT IN (SELECT moment_id FROM moment_tags);
        DELETE FROM tags WHERE user_id = $u AND id NOT IN (SELECT tag_id FROM moment_tags);
        """;

    private readonly string _connectionString;

    /// <summary>
    /// Tagging within this distance of an existing moment of the same video adds to that moment (500 ms, in ticks).
    /// Covers re-tagging the same paused frame, whose reported position can differ by a few milliseconds.
    /// </summary>
    public const long SameMomentWindowTicks = 5_000_000;

    /// <summary>
    /// Initializes a new instance of the <see cref="ContentTagStore"/> class, creating the file and schema if needed.
    /// </summary>
    /// <param name="dbPath">Path of the database file.</param>
    public ContentTagStore(string dbPath)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(dbPath))!);
        _connectionString = new SqliteConnectionStringBuilder
        {
            DataSource = dbPath,
            ForeignKeys = true,
            Pooling = false
        }.ToString();

        using var connection = Open();
        Execute(connection, null, Schema);
    }

    /// <summary>
    /// Gets the user's tags, sorted by name.
    /// </summary>
    /// <param name="userId">The user.</param>
    /// <returns>The tags.</returns>
    public IReadOnlyList<StoredTag> GetTags(Guid userId)
    {
        using var connection = Open();
        using var command = Command(connection, null, """
            SELECT t.name, m.item_id FROM tags t
            LEFT JOIN moment_tags mt ON mt.tag_id = t.id
            LEFT JOIN moments m ON m.id = mt.moment_id
            WHERE t.user_id = $u
            ORDER BY t.name, m.id;
            """);
        command.Parameters.AddWithValue("$u", Key(userId));

        var result = new List<StoredTag>();
        string? current = null;
        List<Guid>? items = null;
        using var reader = command.ExecuteReader();
        while (reader.Read())
        {
            var name = reader.GetString(0);
            if (name != current)
            {
                current = name;
                items = new List<Guid>();
                result.Add(new StoredTag(name, items));
            }

            if (!reader.IsDBNull(1))
            {
                items!.Add(Guid.Parse(reader.GetString(1)));
            }
        }

        return result;
    }

    /// <summary>
    /// Gets the moments carrying a tag.
    /// </summary>
    /// <param name="userId">The user.</param>
    /// <param name="tag">The tag name.</param>
    /// <returns>The moments, or null if the user has no such tag.</returns>
    public IReadOnlyList<StoredMoment>? GetMoments(Guid userId, string tag)
    {
        using var connection = Open();
        var tagId = FindTagId(connection, null, userId, tag);
        if (tagId is null)
        {
            return null;
        }

        using var command = Command(connection, null, """
            SELECT m.id FROM moments m JOIN moment_tags mt ON mt.moment_id = m.id
            WHERE m.user_id = $u AND mt.tag_id = $t
            ORDER BY m.item_id, m.position_ticks;
            """);
        command.Parameters.AddWithValue("$u", Key(userId));
        command.Parameters.AddWithValue("$t", tagId.Value);
        var ids = new List<long>();
        using (var reader = command.ExecuteReader())
        {
            while (reader.Read())
            {
                ids.Add(reader.GetInt64(0));
            }
        }

        return ids.Select(id => ReadMoment(connection, null, userId, id)!).ToList();
    }

    /// <summary>
    /// Gets one of the user's moments.
    /// </summary>
    /// <param name="userId">The user.</param>
    /// <param name="momentId">The moment id.</param>
    /// <returns>The moment, or null if it isn't the user's.</returns>
    public StoredMoment? GetMoment(Guid userId, long momentId)
    {
        using var connection = Open();
        return ReadMoment(connection, null, userId, momentId);
    }

    /// <summary>
    /// Adds tags at a position in a video, creating the moment and tags as needed.
    /// Adding within <see cref="SameMomentWindowTicks"/> of an existing moment of the video reuses the nearest one.
    /// </summary>
    /// <param name="userId">The user.</param>
    /// <param name="itemId">The video item.</param>
    /// <param name="positionTicks">The position, in ticks.</param>
    /// <param name="tags">Normalized tag names; at least one.</param>
    /// <returns>The moment with all its tags.</returns>
    public StoredMoment AddMoment(Guid userId, Guid itemId, long positionTicks, IReadOnlyCollection<string> tags)
    {
        ArgumentNullException.ThrowIfNull(tags);
        if (tags.Count == 0)
        {
            throw new ArgumentException("At least one tag is required.", nameof(tags));
        }

        using var connection = Open();
        using var transaction = connection.BeginTransaction();
        var user = Key(userId);

        var momentId = FindNearestInWindow(connection, transaction, user, Key(itemId), positionTicks)
            ?? InsertMoment(connection, transaction, user, itemId, positionTicks);
        LinkTags(connection, transaction, userId, momentId, tags);

        var moment = ReadMoment(connection, transaction, userId, momentId)!;
        transaction.Commit();
        return moment;
    }

    /// <summary>
    /// Finds the user's current moment in a video at a position: the moment <see cref="AddMoment"/> would reuse
    /// there (nearest within <see cref="SameMomentWindowTicks"/>), else the latest one at or before the position.
    /// </summary>
    /// <param name="userId">The user.</param>
    /// <param name="itemId">The video item.</param>
    /// <param name="positionTicks">The playback position, in ticks.</param>
    /// <returns>The moment, or null if the video has none at or before the position.</returns>
    public StoredMoment? GetCurrentMoment(Guid userId, Guid itemId, long positionTicks)
    {
        using var connection = Open();
        var user = Key(userId);
        var item = Key(itemId);
        var momentId = FindNearestInWindow(connection, null, user, item, positionTicks);
        if (momentId is null)
        {
            using var latest = Command(connection, null, """
                SELECT id FROM moments
                WHERE user_id = $u AND item_id = $i AND position_ticks <= $p
                ORDER BY position_ticks DESC, id DESC
                LIMIT 1;
                """);
            latest.Parameters.AddWithValue("$u", user);
            latest.Parameters.AddWithValue("$i", item);
            latest.Parameters.AddWithValue("$p", positionTicks);
            momentId = latest.ExecuteScalar() as long?;
        }

        return momentId is long id ? ReadMoment(connection, null, userId, id) : null;
    }

    /// <summary>
    /// Replaces a moment's tags with exactly the given set, keeping its position; tags left with no moments are removed.
    /// </summary>
    /// <param name="userId">The user.</param>
    /// <param name="momentId">The moment id.</param>
    /// <param name="tags">Normalized tag names; at least one.</param>
    /// <returns>The updated moment, or null if the user has no such moment.</returns>
    public StoredMoment? ReplaceTags(Guid userId, long momentId, IReadOnlyCollection<string> tags)
    {
        ArgumentNullException.ThrowIfNull(tags);
        if (tags.Count == 0)
        {
            throw new ArgumentException("At least one tag is required.", nameof(tags));
        }

        using var connection = Open();
        using var transaction = connection.BeginTransaction();
        using (var owned = Command(connection, transaction, "SELECT id FROM moments WHERE id = $m AND user_id = $u;"))
        {
            owned.Parameters.AddWithValue("$m", momentId);
            owned.Parameters.AddWithValue("$u", Key(userId));
            if (owned.ExecuteScalar() is not long)
            {
                return null;
            }
        }

        using (var unlink = Command(connection, transaction, "DELETE FROM moment_tags WHERE moment_id = $m;"))
        {
            unlink.Parameters.AddWithValue("$m", momentId);
            unlink.ExecuteNonQuery();
        }

        LinkTags(connection, transaction, userId, momentId, tags);
        RemoveOrphans(connection, transaction, userId);
        var moment = ReadMoment(connection, transaction, userId, momentId)!;
        transaction.Commit();
        return moment;
    }

    /// <summary>
    /// Deletes a tag; moments left with no tags are deleted too.
    /// </summary>
    /// <param name="userId">The user.</param>
    /// <param name="tag">The tag name.</param>
    /// <returns>Whether the user had the tag.</returns>
    public bool DeleteTag(Guid userId, string tag)
    {
        using var connection = Open();
        using var transaction = connection.BeginTransaction();
        int deleted;
        using (var command = Command(connection, transaction, "DELETE FROM tags WHERE user_id = $u AND name = $n;"))
        {
            command.Parameters.AddWithValue("$u", Key(userId));
            command.Parameters.AddWithValue("$n", tag);
            deleted = command.ExecuteNonQuery();
        }

        RemoveOrphans(connection, transaction, userId);
        transaction.Commit();
        return deleted > 0;
    }

    /// <summary>
    /// Removes one tag from one moment; the moment is deleted if no tags remain.
    /// </summary>
    /// <param name="userId">The user.</param>
    /// <param name="momentId">The moment id.</param>
    /// <param name="tag">The tag name.</param>
    /// <returns>Whether the user's moment carried the tag.</returns>
    public bool RemoveTagFromMoment(Guid userId, long momentId, string tag)
    {
        using var connection = Open();
        using var transaction = connection.BeginTransaction();
        int deleted;
        using (var command = Command(connection, transaction, """
            DELETE FROM moment_tags
            WHERE moment_id = (SELECT id FROM moments WHERE id = $m AND user_id = $u)
              AND tag_id = (SELECT id FROM tags WHERE user_id = $u AND name = $n);
            """))
        {
            command.Parameters.AddWithValue("$m", momentId);
            command.Parameters.AddWithValue("$u", Key(userId));
            command.Parameters.AddWithValue("$n", tag);
            deleted = command.ExecuteNonQuery();
        }

        RemoveOrphans(connection, transaction, userId);
        transaction.Commit();
        return deleted > 0;
    }

    /// <summary>
    /// Gets all of the user's moments.
    /// </summary>
    /// <param name="userId">The user.</param>
    /// <returns>The moments, ordered by video then position, each with its tags sorted.</returns>
    public IReadOnlyList<StoredMoment> GetAllMoments(Guid userId)
    {
        using var connection = Open();
        return ReadAllMoments(connection, null, userId);
    }

    /// <summary>
    /// Deletes one of the user's moments with all its tags; tags left with no moments are removed.
    /// </summary>
    /// <param name="userId">The user.</param>
    /// <param name="momentId">The moment id.</param>
    /// <returns>Whether the user had the moment.</returns>
    public bool DeleteMoment(Guid userId, long momentId)
    {
        using var connection = Open();
        using var transaction = connection.BeginTransaction();
        int deleted;
        using (var command = Command(connection, transaction, "DELETE FROM moments WHERE id = $m AND user_id = $u;"))
        {
            command.Parameters.AddWithValue("$m", momentId);
            command.Parameters.AddWithValue("$u", Key(userId));
            deleted = command.ExecuteNonQuery();
        }

        RemoveOrphans(connection, transaction, userId);
        transaction.Commit();
        return deleted > 0;
    }

    /// <summary>
    /// Deletes the user's moments whose tags are exactly the given set; tags left with no moments are removed.
    /// </summary>
    /// <param name="userId">The user.</param>
    /// <param name="tags">Normalized tag names, sorted ordinally.</param>
    /// <returns>The number of moments deleted.</returns>
    public int DeleteGroup(Guid userId, IReadOnlyList<string> tags)
    {
        ArgumentNullException.ThrowIfNull(tags);
        using var connection = Open();
        using var transaction = connection.BeginTransaction();
        var ids = ReadAllMoments(connection, transaction, userId)
            .Where(m => m.Tags.SequenceEqual(tags, StringComparer.Ordinal))
            .Select(m => m.MomentId)
            .ToList();
        foreach (var id in ids)
        {
            using var command = Command(connection, transaction, "DELETE FROM moments WHERE id = $m AND user_id = $u;");
            command.Parameters.AddWithValue("$m", id);
            command.Parameters.AddWithValue("$u", Key(userId));
            command.ExecuteNonQuery();
        }

        RemoveOrphans(connection, transaction, userId);
        transaction.Commit();
        return ids.Count;
    }

    /// <inheritdoc />
    public void Dispose()
    {
        // Connections are opened per call and not pooled; nothing to release.
    }

    private static string Key(Guid id) => id.ToString("N", CultureInfo.InvariantCulture);

    private static SqliteCommand Command(SqliteConnection connection, SqliteTransaction? transaction, string sql)
    {
        var command = connection.CreateCommand();
        command.Transaction = transaction;
        command.CommandText = sql;
        return command;
    }

    private static void Execute(SqliteConnection connection, SqliteTransaction? transaction, string sql)
    {
        using var command = Command(connection, transaction, sql);
        command.ExecuteNonQuery();
    }

    private static long? FindNearestInWindow(SqliteConnection connection, SqliteTransaction? transaction, string user, string item, long positionTicks)
    {
        using var nearest = Command(connection, transaction, """
            SELECT id FROM moments
            WHERE user_id = $u AND item_id = $i AND position_ticks BETWEEN $p - $w AND $p + $w
            ORDER BY ABS(position_ticks - $p), id
            LIMIT 1;
            """);
        nearest.Parameters.AddWithValue("$u", user);
        nearest.Parameters.AddWithValue("$i", item);
        nearest.Parameters.AddWithValue("$p", positionTicks);
        nearest.Parameters.AddWithValue("$w", SameMomentWindowTicks);
        return nearest.ExecuteScalar() as long?;
    }

    private static void LinkTags(SqliteConnection connection, SqliteTransaction transaction, Guid userId, long momentId, IEnumerable<string> tags)
    {
        var user = Key(userId);
        foreach (var tag in tags.Distinct(StringComparer.Ordinal))
        {
            using (var insertTag = Command(connection, transaction,
                "INSERT INTO tags (user_id, name) VALUES ($u, $n) ON CONFLICT (user_id, name) DO NOTHING;"))
            {
                insertTag.Parameters.AddWithValue("$u", user);
                insertTag.Parameters.AddWithValue("$n", tag);
                insertTag.ExecuteNonQuery();
            }

            var tagId = FindTagId(connection, transaction, userId, tag)!.Value;
            using var link = Command(connection, transaction,
                "INSERT OR IGNORE INTO moment_tags (moment_id, tag_id) VALUES ($m, $t);");
            link.Parameters.AddWithValue("$m", momentId);
            link.Parameters.AddWithValue("$t", tagId);
            link.ExecuteNonQuery();
        }
    }

    private static long InsertMoment(SqliteConnection connection, SqliteTransaction transaction, string user, Guid itemId, long positionTicks)
    {
        using var insert = Command(connection, transaction, """
            INSERT INTO moments (user_id, item_id, position_ticks) VALUES ($u, $i, $p);
            SELECT last_insert_rowid();
            """);
        insert.Parameters.AddWithValue("$u", user);
        insert.Parameters.AddWithValue("$i", Key(itemId));
        insert.Parameters.AddWithValue("$p", positionTicks);
        return (long)insert.ExecuteScalar()!;
    }

    private static void RemoveOrphans(SqliteConnection connection, SqliteTransaction transaction, Guid userId)
    {
        using var command = Command(connection, transaction, DeleteOrphans);
        command.Parameters.AddWithValue("$u", Key(userId));
        command.ExecuteNonQuery();
    }

    private static long? FindTagId(SqliteConnection connection, SqliteTransaction? transaction, Guid userId, string tag)
    {
        using var command = Command(connection, transaction, "SELECT id FROM tags WHERE user_id = $u AND name = $n;");
        command.Parameters.AddWithValue("$u", Key(userId));
        command.Parameters.AddWithValue("$n", tag);
        return command.ExecuteScalar() is long id ? id : null;
    }

    private static List<StoredMoment> ReadAllMoments(SqliteConnection connection, SqliteTransaction? transaction, Guid userId)
    {
        using var command = Command(connection, transaction, """
            SELECT m.id, m.item_id, m.position_ticks, t.name FROM moments m
            JOIN moment_tags mt ON mt.moment_id = m.id
            JOIN tags t ON t.id = mt.tag_id
            WHERE m.user_id = $u
            ORDER BY m.item_id, m.position_ticks, m.id, t.name;
            """);
        command.Parameters.AddWithValue("$u", Key(userId));

        var result = new List<StoredMoment>();
        long? current = null;
        List<string>? tags = null;
        using var reader = command.ExecuteReader();
        while (reader.Read())
        {
            var id = reader.GetInt64(0);
            if (id != current)
            {
                current = id;
                tags = new List<string>();
                result.Add(new StoredMoment(id, Guid.Parse(reader.GetString(1)), reader.GetInt64(2), tags));
            }

            tags!.Add(reader.GetString(3));
        }

        return result;
    }

    private static StoredMoment? ReadMoment(SqliteConnection connection, SqliteTransaction? transaction, Guid userId, long momentId)
    {
        Guid itemId;
        long position;
        using (var command = Command(connection, transaction,
            "SELECT item_id, position_ticks FROM moments WHERE id = $m AND user_id = $u;"))
        {
            command.Parameters.AddWithValue("$m", momentId);
            command.Parameters.AddWithValue("$u", Key(userId));
            using var reader = command.ExecuteReader();
            if (!reader.Read())
            {
                return null;
            }

            itemId = Guid.Parse(reader.GetString(0));
            position = reader.GetInt64(1);
        }

        var tags = new List<string>();
        using (var command = Command(connection, transaction, """
            SELECT t.name FROM tags t JOIN moment_tags mt ON mt.tag_id = t.id
            WHERE mt.moment_id = $m ORDER BY t.name;
            """))
        {
            command.Parameters.AddWithValue("$m", momentId);
            using var reader = command.ExecuteReader();
            while (reader.Read())
            {
                tags.Add(reader.GetString(0));
            }
        }

        return new StoredMoment(momentId, itemId, position, tags);
    }

    private SqliteConnection Open()
    {
        var connection = new SqliteConnection(_connectionString);
        connection.Open();
        return connection;
    }
}
