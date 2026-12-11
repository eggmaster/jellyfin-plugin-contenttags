using System;
using System.IO;
using System.Linq;
using Jellyfin.Plugin.ContentTags.Data;

namespace Jellyfin.Plugin.ContentTags.Tests;

public sealed class ContentTagStoreTests : IDisposable
{
    private static readonly Guid U1 = Guid.NewGuid();
    private static readonly Guid U2 = Guid.NewGuid();
    private static readonly Guid I1 = Guid.NewGuid();
    private static readonly Guid I2 = Guid.NewGuid();

    private readonly string _dir = Path.Combine(Path.GetTempPath(), "contenttags-tests-" + Guid.NewGuid().ToString("N"));
    private readonly string _dbPath;
    private ContentTagStore _store;

    public ContentTagStoreTests()
    {
        _dbPath = Path.Combine(_dir, "nested", "contenttags.db");
        _store = new ContentTagStore(_dbPath);
    }

    public void Dispose()
    {
        _store.Dispose();
        Directory.Delete(_dir, true);
    }

    [Fact]
    public void AddMoment_CreatesTagsAndMoment()
    {
        _store.AddMoment(U1, I1, 100, new[] { "digging", "barking" });

        var tags = _store.GetTags(U1);
        Assert.Equal(new[] { "barking", "digging" }, tags.Select(t => t.Name));
        Assert.All(tags, t => Assert.Equal(new[] { I1 }, t.MomentItemIds));
    }

    [Fact]
    public void AddMoment_SamePositionTwice_ReusesMoment()
    {
        var first = _store.AddMoment(U1, I1, 100, new[] { "barking" });
        var second = _store.AddMoment(U1, I1, 100, new[] { "barking", "howling" });

        Assert.Equal(first.MomentId, second.MomentId);
        Assert.Single(_store.GetMoments(U1, "barking")!);
        Assert.Equal(new[] { "barking", "howling" }, second.Tags);
    }

    [Fact]
    public void GetMoments_ReturnsItemAndPosition()
    {
        _store.AddMoment(U1, I1, 100, new[] { "barking" });
        _store.AddMoment(U1, I2, 200, new[] { "barking" });

        var moments = _store.GetMoments(U1, "barking")!;
        Assert.Equal(2, moments.Count);
        Assert.Contains(moments, m => m.ItemId == I1 && m.PositionTicks == 100);
        Assert.Contains(moments, m => m.ItemId == I2 && m.PositionTicks == 200);
    }

    [Fact]
    public void Users_AreIsolated()
    {
        var moment = _store.AddMoment(U1, I1, 100, new[] { "barking" });

        Assert.Empty(_store.GetTags(U2));
        Assert.Null(_store.GetMoments(U2, "barking"));
        Assert.Null(_store.GetMoment(U2, moment.MomentId));
        Assert.False(_store.DeleteTag(U2, "barking"));
        Assert.False(_store.RemoveTagFromMoment(U2, moment.MomentId, "barking"));
        Assert.Single(_store.GetMoments(U1, "barking")!);
    }

    [Fact]
    public void DeleteTag_RemovesOrphanMomentsOnly()
    {
        var a = _store.AddMoment(U1, I1, 100, new[] { "barking" });
        var b = _store.AddMoment(U1, I1, 200_000_000, new[] { "barking", "digging" });

        Assert.True(_store.DeleteTag(U1, "barking"));

        Assert.Null(_store.GetMoment(U1, a.MomentId));
        Assert.Equal(new[] { "digging" }, _store.GetMoment(U1, b.MomentId)!.Tags);
        Assert.Equal(new[] { "digging" }, _store.GetTags(U1).Select(t => t.Name));
    }

    [Fact]
    public void RemoveTagFromMoment_LastTag_DeletesMoment()
    {
        var a = _store.AddMoment(U1, I1, 100, new[] { "barking" });

        Assert.True(_store.RemoveTagFromMoment(U1, a.MomentId, "barking"));

        Assert.Null(_store.GetMoment(U1, a.MomentId));
    }

    [Fact]
    public void RemoveTagFromMoment_TagsLastMoment_RemovesTag()
    {
        var a = _store.AddMoment(U1, I1, 100, new[] { "barking", "digging" });
        _store.AddMoment(U1, I2, 100, new[] { "digging" });

        Assert.True(_store.RemoveTagFromMoment(U1, a.MomentId, "barking"));

        Assert.Null(_store.GetMoments(U1, "barking"));
        Assert.Equal(new[] { "digging" }, _store.GetTags(U1).Select(t => t.Name));
    }

    [Fact]
    public void AddMoment_WithinHalfSecond_ReusesMoment()
    {
        // Phone re-tags the same paused frame a few ms off from the first tap
        var first = _store.AddMoment(U1, I1, 120_000_000, new[] { "barking" });
        var second = _store.AddMoment(U1, I1, 120_000_000 + 4_990_000, new[] { "digging" });
        var before = _store.AddMoment(U1, I1, 120_000_000 - 4_990_000, new[] { "howling" });

        Assert.Equal(first.MomentId, second.MomentId);
        Assert.Equal(first.MomentId, before.MomentId);
        Assert.Equal(new[] { "barking", "digging", "howling" }, before.Tags);
        Assert.Equal(120_000_000, before.PositionTicks);
    }

    [Fact]
    public void AddMoment_MoreThanHalfSecondApart_IsNewMoment()
    {
        var first = _store.AddMoment(U1, I1, 120_000_000, new[] { "barking" });
        var second = _store.AddMoment(U1, I1, 120_000_000 + 5_010_000, new[] { "barking" });
        var otherItem = _store.AddMoment(U1, I2, 120_000_000, new[] { "barking" });
        var otherUser = _store.AddMoment(U2, I1, 120_000_000, new[] { "barking" });

        Assert.NotEqual(first.MomentId, second.MomentId);
        Assert.NotEqual(first.MomentId, otherItem.MomentId);
        Assert.NotEqual(first.MomentId, otherUser.MomentId);
    }

    [Fact]
    public void RemoveTagFromMoment_KeepsOtherTags()
    {
        var a = _store.AddMoment(U1, I1, 100, new[] { "barking", "digging" });

        Assert.True(_store.RemoveTagFromMoment(U1, a.MomentId, "barking"));

        Assert.Equal(new[] { "digging" }, _store.GetMoment(U1, a.MomentId)!.Tags);
    }

    [Fact]
    public void RemoveTagFromMoment_OtherUser_ReturnsFalse()
    {
        var a = _store.AddMoment(U1, I1, 100, new[] { "barking" });
        _store.AddMoment(U2, I1, 100, new[] { "barking" });

        Assert.False(_store.RemoveTagFromMoment(U2, a.MomentId, "barking"));
        Assert.NotNull(_store.GetMoment(U1, a.MomentId));
    }

    [Fact]
    public void RemoveTagFromMoment_TagNotOnMoment_ReturnsFalse()
    {
        var a = _store.AddMoment(U1, I1, 100, new[] { "barking" });
        _store.AddMoment(U1, I2, 100, new[] { "digging" });

        Assert.False(_store.RemoveTagFromMoment(U1, a.MomentId, "digging"));
        Assert.NotNull(_store.GetMoment(U1, a.MomentId));
    }

    [Fact]
    public void Data_SurvivesReopen()
    {
        _store.AddMoment(U1, I1, 100, new[] { "barking" });
        _store.Dispose();

        _store = new ContentTagStore(_dbPath);

        Assert.Single(_store.GetMoments(U1, "barking")!);
    }

    [Fact]
    public void GetAllMoments_ReturnsUsersMomentsWithSortedTags()
    {
        _store.AddMoment(U1, I1, 100, new[] { "digging", "barking" });
        _store.AddMoment(U1, I2, 900_000_000, new[] { "howling" });
        _store.AddMoment(U2, I1, 100, new[] { "other" });

        var all = _store.GetAllMoments(U1);

        Assert.Equal(2, all.Count);
        Assert.Contains(all, m => m.ItemId == I1 && m.Tags.SequenceEqual(new[] { "barking", "digging" }));
        Assert.Contains(all, m => m.ItemId == I2 && m.Tags.SequenceEqual(new[] { "howling" }));
    }

    [Fact]
    public void DeleteMoment_RemovesMomentAndOrphanTags()
    {
        var keep = _store.AddMoment(U1, I1, 100, new[] { "barking" });
        var gone = _store.AddMoment(U1, I1, 900_000_000, new[] { "barking", "digging" });

        Assert.True(_store.DeleteMoment(U1, gone.MomentId));

        Assert.Equal(new[] { keep.MomentId }, _store.GetAllMoments(U1).Select(m => m.MomentId));
        Assert.Equal(new[] { "barking" }, _store.GetTags(U1).Select(t => t.Name));
    }

    [Fact]
    public void DeleteMoment_OtherUser_ReturnsFalseAndKeepsIt()
    {
        var moment = _store.AddMoment(U1, I1, 100, new[] { "barking" });

        Assert.False(_store.DeleteMoment(U2, moment.MomentId));
        Assert.Single(_store.GetAllMoments(U1));
    }

    [Fact]
    public void DeleteGroup_DeletesExactMatchesOnly()
    {
        _store.AddMoment(U1, I1, 100, new[] { "barking" });
        _store.AddMoment(U1, I1, 900_000_000, new[] { "barking", "digging" });
        _store.AddMoment(U1, I2, 100, new[] { "barking", "digging" });
        _store.AddMoment(U2, I1, 100, new[] { "barking", "digging" });

        Assert.Equal(2, _store.DeleteGroup(U1, new[] { "barking", "digging" }));

        var left = Assert.Single(_store.GetAllMoments(U1));
        Assert.Equal(new[] { "barking" }, left.Tags);
        Assert.Equal(new[] { "barking" }, _store.GetTags(U1).Select(t => t.Name));
        Assert.Single(_store.GetAllMoments(U2));
    }

    [Fact]
    public void DeleteGroup_NoMatch_ReturnsZero()
    {
        _store.AddMoment(U1, I1, 100, new[] { "barking", "digging" });

        Assert.Equal(0, _store.DeleteGroup(U1, new[] { "barking" }));
        Assert.Single(_store.GetAllMoments(U1));
    }

    private const long Second = 10_000_000;

    [Fact]
    public void GetCurrentMoment_NoMoments_ReturnsNull()
    {
        Assert.Null(_store.GetCurrentMoment(U1, I1, 45 * Second));
    }

    [Fact]
    public void GetCurrentMoment_ReturnsLatestAtOrBefore()
    {
        var early = _store.AddMoment(U1, I1, 10 * Second, new[] { "a" });
        var late = _store.AddMoment(U1, I1, 60 * Second, new[] { "b" });

        Assert.Equal(early.MomentId, _store.GetCurrentMoment(U1, I1, 45 * Second)!.MomentId);
        Assert.Equal(late.MomentId, _store.GetCurrentMoment(U1, I1, 60 * Second)!.MomentId);
        Assert.Null(_store.GetCurrentMoment(U1, I1, 5 * Second));
    }

    [Fact]
    public void GetCurrentMoment_MomentJustAfterWithinWindow_IsCurrent()
    {
        var early = _store.AddMoment(U1, I1, 10 * Second, new[] { "a" });
        var after = _store.AddMoment(U1, I1, 205 * Second / 10, new[] { "b" });

        Assert.Equal(after.MomentId, _store.GetCurrentMoment(U1, I1, 20 * Second)!.MomentId);
        Assert.Equal(early.MomentId, _store.GetCurrentMoment(U1, I1, (20 * Second) - 1)!.MomentId);
    }

    [Fact]
    public void GetCurrentMoment_NearestInWindowBeatsLatestBefore()
    {
        _store.AddMoment(U1, I1, 196 * Second / 10, new[] { "a" });
        var nearest = _store.AddMoment(U1, I1, 203 * Second / 10, new[] { "b" });

        Assert.Equal(nearest.MomentId, _store.GetCurrentMoment(U1, I1, 20 * Second)!.MomentId);
    }

    [Fact]
    public void GetCurrentMoment_AgreesWithAddMoment()
    {
        _store.AddMoment(U1, I1, 10 * Second, new[] { "a" });
        _store.AddMoment(U1, I1, 205 * Second / 10, new[] { "b" });

        var current = _store.GetCurrentMoment(U1, I1, 20 * Second)!;
        var merged = _store.AddMoment(U1, I1, 20 * Second, new[] { "x" });

        Assert.Equal(current.MomentId, merged.MomentId);
    }

    [Fact]
    public void GetCurrentMoment_IsScopedToUserAndItem()
    {
        _store.AddMoment(U1, I1, 10 * Second, new[] { "a" });

        Assert.Null(_store.GetCurrentMoment(U2, I1, 45 * Second));
        Assert.Null(_store.GetCurrentMoment(U1, I2, 45 * Second));
    }

    [Fact]
    public void ReplaceTags_ReplacesExactlyAndKeepsPosition()
    {
        var moment = _store.AddMoment(U1, I1, 10 * Second, new[] { "a", "b" });

        var replaced = _store.ReplaceTags(U1, moment.MomentId, new[] { "b", "c" })!;

        Assert.Equal(moment.MomentId, replaced.MomentId);
        Assert.Equal(10 * Second, replaced.PositionTicks);
        Assert.Equal(new[] { "b", "c" }, replaced.Tags);
        Assert.Equal(new[] { "b", "c" }, _store.GetTags(U1).Select(t => t.Name));
    }

    [Fact]
    public void ReplaceTags_SameSet_IsNoOp()
    {
        var moment = _store.AddMoment(U1, I1, 10 * Second, new[] { "a" });

        var replaced = _store.ReplaceTags(U1, moment.MomentId, new[] { "a" })!;

        Assert.Equal(moment.MomentId, replaced.MomentId);
        Assert.Equal(new[] { "a" }, replaced.Tags);
    }

    [Fact]
    public void ReplaceTags_OtherUsersMoment_ReturnsNullAndChangesNothing()
    {
        var moment = _store.AddMoment(U1, I1, 10 * Second, new[] { "a" });

        Assert.Null(_store.ReplaceTags(U2, moment.MomentId, new[] { "b" }));
        Assert.Equal(new[] { "a" }, _store.GetMoment(U1, moment.MomentId)!.Tags);
        Assert.Empty(_store.GetTags(U2));
    }

    [Fact]
    public void ReplaceTags_Empty_Throws()
    {
        var moment = _store.AddMoment(U1, I1, 10 * Second, new[] { "a" });

        Assert.Throws<ArgumentException>(() => _store.ReplaceTags(U1, moment.MomentId, Array.Empty<string>()));
        Assert.Equal(new[] { "a" }, _store.GetMoment(U1, moment.MomentId)!.Tags);
    }
}
