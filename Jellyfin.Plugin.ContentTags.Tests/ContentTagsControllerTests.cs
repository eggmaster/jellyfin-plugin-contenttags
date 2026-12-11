using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Claims;
using Jellyfin.Plugin.ContentTags.Api;
using Jellyfin.Plugin.ContentTags.Data;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Library;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;
using Moq;

namespace Jellyfin.Plugin.ContentTags.Tests;

public sealed class ContentTagsControllerTests : IDisposable
{
    private static readonly Guid UserA = Guid.NewGuid();
    private static readonly Guid UserB = Guid.NewGuid();

    private readonly string _dir = Path.Combine(Path.GetTempPath(), "contenttags-api-" + Guid.NewGuid().ToString("N"));
    private readonly ContentTagStore _store;
    private readonly Mock<ILibraryManager> _library = new();
    private readonly Dictionary<Guid, Video> _visible = new();

    public ContentTagsControllerTests()
    {
        _store = new ContentTagStore(Path.Combine(_dir, "contenttags.db"));
        _library
            .Setup(l => l.GetItemById<BaseItem>(It.IsAny<Guid>(), It.IsAny<Guid>()))
            .Returns((Guid id, Guid _) => _visible.TryGetValue(id, out var v) ? v : null);
    }

    public void Dispose()
    {
        _store.Dispose();
        Directory.Delete(_dir, true);
    }

    [Fact]
    public void CreateMoment_NormalizesTags_ReturnsDto()
    {
        var item = AddVideo("Rex at the beach");

        var result = Controller(UserA).CreateMoment(Request(item, 1_000, "Barking"));

        var dto = result.Value!;
        Assert.Equal(new[] { "barking" }, dto.Tags);
        Assert.Equal("Rex at the beach", dto.ItemName);
        Assert.Equal(item, dto.ItemId);
        Assert.Equal(1_000, dto.PositionTicks);
    }

    [Theory]
    [InlineData("has space")]
    [InlineData("")]
    public void CreateMoment_InvalidTag_Returns400(string tag)
    {
        var item = AddVideo("Rex");

        var result = Controller(UserA).CreateMoment(Request(item, 1_000, tag));

        Assert.IsType<BadRequestObjectResult>(result.Result);
        Assert.Empty(_store.GetTags(UserA));
    }

    [Fact]
    public void CreateMoment_EmptyTags_Returns400()
    {
        var item = AddVideo("Rex");

        var result = Controller(UserA).CreateMoment(Request(item, 1_000));

        Assert.IsType<BadRequestObjectResult>(result.Result);
    }

    [Fact]
    public void CreateMoment_NegativePosition_Returns400()
    {
        var item = AddVideo("Rex");

        var result = Controller(UserA).CreateMoment(Request(item, -1, "barking"));

        Assert.IsType<BadRequestObjectResult>(result.Result);
    }

    [Fact]
    public void CreateMoment_ItemNotVisible_Returns404()
    {
        var result = Controller(UserA).CreateMoment(Request(Guid.NewGuid(), 1_000, "barking"));

        Assert.IsType<NotFoundResult>(result.Result);
        Assert.Empty(_store.GetTags(UserA));
    }

    [Fact]
    public void GetTags_ExcludesMomentsForInvisibleItems()
    {
        var visible = AddVideo("Visible");
        var hidden = AddVideo("Hidden");
        var controller = Controller(UserA);
        controller.CreateMoment(Request(visible, 1, "barking"));
        controller.CreateMoment(Request(hidden, 1, "barking"));
        _visible.Remove(hidden);

        var tags = controller.GetTags().Value!;
        var moments = controller.GetMoments("barking").Value!;

        Assert.Equal(1, Assert.Single(tags).MomentCount);
        Assert.Equal(visible, Assert.Single(moments).ItemId);
    }

    [Fact]
    public void GetTags_SortedByName()
    {
        var item = AddVideo("Rex");
        var controller = Controller(UserA);
        controller.CreateMoment(Request(item, 1, "howling", "barking", "digging"));

        Assert.Equal(new[] { "barking", "digging", "howling" }, controller.GetTags().Value!.Select(t => t.Name));
    }

    [Fact]
    public void GetMoments_SortedByItemNameThenPosition()
    {
        var zeta = AddVideo("Zeta");
        var alpha = AddVideo("alpha");
        var controller = Controller(UserA);
        controller.CreateMoment(Request(zeta, 5, "barking"));
        controller.CreateMoment(Request(alpha, 900_000_000, "barking"));
        controller.CreateMoment(Request(alpha, 20_000_000, "barking"));

        var moments = controller.GetMoments("barking").Value!;

        Assert.Equal(
            new[] { (alpha, 20_000_000L), (alpha, 900_000_000L), (zeta, 5L) },
            moments.Select(m => (m.ItemId, m.PositionTicks)));
    }

    [Fact]
    public void GetMoments_NormalizesRouteName()
    {
        var item = AddVideo("Rex");
        var controller = Controller(UserA);
        controller.CreateMoment(Request(item, 1, "barking"));

        Assert.Single(controller.GetMoments("Barking").Value!);
    }

    [Fact]
    public void GetMoments_UnknownTag_Returns404()
    {
        Assert.IsType<NotFoundResult>(Controller(UserA).GetMoments("barking").Result);
        Assert.IsType<NotFoundResult>(Controller(UserA).GetMoments("not valid").Result);
    }

    [Fact]
    public void DeleteMomentTag_OtherUsersMoment_Returns404AndLeavesDataIntact()
    {
        var item = AddVideo("Rex");
        var moment = Controller(UserA).CreateMoment(Request(item, 1, "barking")).Value!;

        var result = Controller(UserB).RemoveTagFromMoment(moment.MomentId, "barking");

        Assert.IsType<NotFoundResult>(result);
        Assert.Single(Controller(UserA).GetMoments("barking").Value!);
    }

    [Fact]
    public void DeleteMomentTag_Own_Returns204()
    {
        var item = AddVideo("Rex");
        var controller = Controller(UserA);
        var moment = controller.CreateMoment(Request(item, 1, "barking")).Value!;

        Assert.IsType<NoContentResult>(controller.RemoveTagFromMoment(moment.MomentId, "barking"));
        Assert.IsType<NotFoundResult>(controller.GetMoments("barking").Result);
        Assert.Empty(controller.GetTags().Value!);
    }

    [Fact]
    public void DeleteTag_OtherUsersTag_Returns404AndLeavesDataIntact()
    {
        var item = AddVideo("Rex");
        Controller(UserA).CreateMoment(Request(item, 1, "barking"));

        Assert.IsType<NotFoundResult>(Controller(UserB).DeleteTag("barking"));
        Assert.Single(Controller(UserA).GetTags().Value!);
    }

    [Fact]
    public void DeleteTag_Unknown_Returns404()
    {
        Assert.IsType<NotFoundResult>(Controller(UserA).DeleteTag("barking"));
    }

    [Fact]
    public void DeleteTag_Known_Returns204()
    {
        var item = AddVideo("Rex");
        var controller = Controller(UserA);
        controller.CreateMoment(Request(item, 1, "barking"));

        Assert.IsType<NoContentResult>(controller.DeleteTag("barking"));
        Assert.Empty(controller.GetTags().Value!);
    }

    [Fact]
    public void GetGroups_OneEntryPerExactSet_SortedByKey()
    {
        var rex = AddVideo("Rex");
        var c = Controller(UserA);
        c.CreateMoment(Request(rex, 10_000_000, "chase"));
        c.CreateMoment(Request(rex, 20_000_000, "dialogue", "chase"));
        c.CreateMoment(Request(rex, 30_000_000, "chase", "dialogue"));
        c.CreateMoment(Request(rex, 40_000_000, "chase_x"));

        var groups = c.GetGroups().Value!;

        Assert.Equal(
            new[] { ("chase", 1), ("chase,dialogue", 2), ("chase_x", 1) },
            groups.Select(g => (string.Join(",", g.Tags), g.MomentCount)));
    }

    [Fact]
    public void GetGroups_OmitsGroupsWithOnlyHiddenMoments()
    {
        var visible = AddVideo("Visible");
        var hidden = AddVideo("Hidden");
        var c = Controller(UserA);
        c.CreateMoment(Request(visible, 10_000_000, "a"));
        c.CreateMoment(Request(hidden, 10_000_000, "a"));
        c.CreateMoment(Request(hidden, 20_000_000, "a", "b"));
        _visible.Remove(hidden);

        var group = Assert.Single(c.GetGroups().Value!);
        Assert.Equal(new[] { "a" }, group.Tags);
        Assert.Equal(1, group.MomentCount);
        Assert.IsType<NotFoundResult>(c.GetGroupMoments("a,b").Result);
    }

    [Fact]
    public void GetGroupMoments_ExactMatchOnly_AnyOrderAndCase()
    {
        var rex = AddVideo("Rex");
        var c = Controller(UserA);
        c.CreateMoment(Request(rex, 10_000_000, "a"));
        var both = c.CreateMoment(Request(rex, 20_000_000, "a", "b")).Value!;

        Assert.Equal(both.MomentId, Assert.Single(c.GetGroupMoments("B,a").Value!).MomentId);
        Assert.Single(c.GetGroupMoments("a").Value!);
    }

    [Fact]
    public void GetGroupMoments_SortedByItemNameThenPosition()
    {
        var zeta = AddVideo("Zeta");
        var alpha = AddVideo("alpha");
        var c = Controller(UserA);
        c.CreateMoment(Request(zeta, 5, "a", "b"));
        c.CreateMoment(Request(alpha, 900_000_000, "a", "b"));
        c.CreateMoment(Request(alpha, 20_000_000, "a", "b"));

        Assert.Equal(
            new[] { (alpha, 20_000_000L), (alpha, 900_000_000L), (zeta, 5L) },
            c.GetGroupMoments("a,b").Value!.Select(m => (m.ItemId, m.PositionTicks)));
    }

    [Theory]
    [InlineData(null)]
    [InlineData("")]
    [InlineData("a,,b")]
    [InlineData("not valid")]
    public void GroupRoutes_BadTags_Return400(string? tags)
    {
        var c = Controller(UserA);
        Assert.IsAssignableFrom<BadRequestObjectResult>(c.GetGroupMoments(tags).Result);
        Assert.IsAssignableFrom<BadRequestObjectResult>(c.DeleteGroup(tags));
    }

    [Fact]
    public void GetGroupMoments_UnknownGroup_Returns404()
    {
        Assert.IsType<NotFoundResult>(Controller(UserA).GetGroupMoments("a").Result);
    }

    [Fact]
    public void DeleteMoment_Own_Returns204_OtherUsers_Returns404()
    {
        var rex = AddVideo("Rex");
        var moment = Controller(UserA).CreateMoment(Request(rex, 1, "a", "b")).Value!;

        Assert.IsType<NotFoundResult>(Controller(UserB).DeleteMoment(moment.MomentId));
        Assert.Single(Controller(UserA).GetGroups().Value!);

        Assert.IsType<NoContentResult>(Controller(UserA).DeleteMoment(moment.MomentId));
        Assert.Empty(Controller(UserA).GetGroups().Value!);
        Assert.Empty(Controller(UserA).GetTags().Value!);
    }

    [Fact]
    public void DeleteGroup_DeletesHiddenMomentsToo_LeavesOtherGroups()
    {
        var visible = AddVideo("Visible");
        var hidden = AddVideo("Hidden");
        var c = Controller(UserA);
        c.CreateMoment(Request(visible, 10_000_000, "a", "b"));
        c.CreateMoment(Request(hidden, 10_000_000, "a", "b"));
        c.CreateMoment(Request(visible, 20_000_000, "a"));
        _visible.Remove(hidden);

        Assert.IsType<NoContentResult>(c.DeleteGroup("b,a"));

        _visible[hidden] = new Video { Id = hidden, Name = "Hidden" };
        Assert.Equal(new[] { "a" }, Assert.Single(c.GetGroups().Value!).Tags);
    }

    [Fact]
    public void DeleteGroup_OtherUsersGroup_Returns404AndLeavesDataIntact()
    {
        var rex = AddVideo("Rex");
        Controller(UserA).CreateMoment(Request(rex, 1, "a", "b"));

        Assert.IsType<NotFoundResult>(Controller(UserB).DeleteGroup("a,b"));
        Assert.Single(Controller(UserA).GetGroups().Value!);
    }

    [Fact]
    public void GroupRoutes_RepeatedTagsParameter_Return400AndDeleteNothing()
    {
        var rex = AddVideo("Rex");
        Controller(UserA).CreateMoment(Request(rex, 1, "a"));
        var c = Controller(UserA);
        c.HttpContext.Request.QueryString = new QueryString("?tags=a&tags=b");

        Assert.IsAssignableFrom<BadRequestObjectResult>(c.DeleteGroup("a"));
        Assert.IsAssignableFrom<BadRequestObjectResult>(c.GetGroupMoments("a").Result);
        Assert.Single(Controller(UserA).GetGroups().Value!);
    }

    [Fact]
    public void GetCurrentMoment_ReturnsMomentDto()
    {
        var rex = AddVideo("Rex");
        Controller(UserA).CreateMoment(Request(rex, 100_000_000, "a"));

        var dto = Controller(UserA).GetCurrentMoment(rex, 450_000_000).Value!;

        Assert.Equal("Rex", dto.ItemName);
        Assert.Equal(100_000_000, dto.PositionTicks);
        Assert.Equal(new[] { "a" }, dto.Tags);
    }

    [Fact]
    public void GetCurrentMoment_None_Returns204()
    {
        var rex = AddVideo("Rex");

        Assert.IsType<NoContentResult>(Controller(UserA).GetCurrentMoment(rex, 450_000_000).Result);
    }

    [Theory]
    [InlineData(null)]
    [InlineData(-1L)]
    public void GetCurrentMoment_MissingOrNegativePosition_Returns400(long? position)
    {
        var rex = AddVideo("Rex");

        Assert.IsType<BadRequestObjectResult>(Controller(UserA).GetCurrentMoment(rex, position).Result);
    }

    [Fact]
    public void GetCurrentMoment_HiddenItem_Returns404()
    {
        var rex = AddVideo("Rex");
        Controller(UserA).CreateMoment(Request(rex, 100, "a"));
        _visible.Remove(rex);

        Assert.IsType<NotFoundResult>(Controller(UserA).GetCurrentMoment(rex, 450_000_000).Result);
    }

    [Fact]
    public void GetCurrentMoment_OtherUser_Returns204()
    {
        var rex = AddVideo("Rex");
        Controller(UserA).CreateMoment(Request(rex, 100, "a"));

        Assert.IsType<NoContentResult>(Controller(UserB).GetCurrentMoment(rex, 450_000_000).Result);
    }

    [Fact]
    public void ReplaceTags_ReturnsUpdatedMoment()
    {
        var rex = AddVideo("Rex");
        var moment = Controller(UserA).CreateMoment(Request(rex, 100, "A", "b")).Value!;

        var dto = Controller(UserA).ReplaceTags(moment.MomentId, new ReplaceTagsRequest { Tags = new[] { "B", "c" } }).Value!;

        Assert.Equal(moment.MomentId, dto.MomentId);
        Assert.Equal(new[] { "b", "c" }, dto.Tags);
        Assert.Equal("Rex", dto.ItemName);
    }

    [Theory]
    [InlineData("")]
    [InlineData(null)]
    [InlineData("bad-name")]
    public void ReplaceTags_EmptyOrInvalid_Returns400AndKeepsTags(string? csv)
    {
        var tags = csv?.Split(',', StringSplitOptions.RemoveEmptyEntries);
        var rex = AddVideo("Rex");
        var moment = Controller(UserA).CreateMoment(Request(rex, 100, "a")).Value!;

        var result = Controller(UserA).ReplaceTags(moment.MomentId, new ReplaceTagsRequest { Tags = tags });

        Assert.IsType<BadRequestObjectResult>(result.Result);
        Assert.Equal(new[] { "a" }, _store.GetMoment(UserA, moment.MomentId)!.Tags);
    }

    [Fact]
    public void ReplaceTags_OtherUsersMoment_Returns404AndChangesNothing()
    {
        var rex = AddVideo("Rex");
        var moment = Controller(UserA).CreateMoment(Request(rex, 100, "a")).Value!;

        var result = Controller(UserB).ReplaceTags(moment.MomentId, new ReplaceTagsRequest { Tags = new[] { "b" } });

        Assert.IsType<NotFoundResult>(result.Result);
        Assert.Equal(new[] { "a" }, _store.GetMoment(UserA, moment.MomentId)!.Tags);
    }

    [Fact]
    public void ReplaceTags_HiddenItem_Returns404AndChangesNothing()
    {
        var rex = AddVideo("Rex");
        var moment = Controller(UserA).CreateMoment(Request(rex, 100, "a")).Value!;
        _visible.Remove(rex);

        var result = Controller(UserA).ReplaceTags(moment.MomentId, new ReplaceTagsRequest { Tags = new[] { "b" } });

        Assert.IsType<NotFoundResult>(result.Result);
        Assert.Equal(new[] { "a" }, _store.GetMoment(UserA, moment.MomentId)!.Tags);
    }

    [Fact]
    public void ReplaceTags_AcceptsPutAndPost()
    {
        // The Android SDK can't send PUT, so the same route also answers POST.
        var method = typeof(ContentTagsController).GetMethod(nameof(ContentTagsController.ReplaceTags))!;
        var routes = method.GetCustomAttributes(typeof(Microsoft.AspNetCore.Mvc.Routing.HttpMethodAttribute), false)
            .Cast<Microsoft.AspNetCore.Mvc.Routing.HttpMethodAttribute>()
            .SelectMany(a => a.HttpMethods.Select(m => m + " " + a.Template))
            .OrderBy(x => x, StringComparer.Ordinal);

        Assert.Equal(new[] { "POST Moments/{momentId}/Tags", "PUT Moments/{momentId}/Tags" }, routes);
    }

    private static CreateMomentRequest Request(Guid item, long position, params string[] tags)
        => new() { ItemId = item, PositionTicks = position, Tags = tags };

    private Guid AddVideo(string name)
    {
        var id = Guid.NewGuid();
        _visible[id] = new Video { Id = id, Name = name };
        return id;
    }

    private ContentTagsController Controller(Guid userId)
    {
        var principal = new ClaimsPrincipal(new ClaimsIdentity(
            new[] { new Claim("Jellyfin-UserId", userId.ToString()) },
            "Test"));
        return new ContentTagsController(_store, _library.Object)
        {
            ControllerContext = new ControllerContext { HttpContext = new DefaultHttpContext { User = principal } }
        };
    }
}
