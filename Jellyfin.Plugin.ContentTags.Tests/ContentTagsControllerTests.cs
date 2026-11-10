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
