using System;
using System.Collections.Generic;
using System.Diagnostics.CodeAnalysis;
using System.Linq;
using Jellyfin.Plugin.ContentTags.Data;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Library;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;

namespace Jellyfin.Plugin.ContentTags.Api;

/// <summary>
/// Content Tags endpoints. Everything is scoped to the calling user.
/// </summary>
[ApiController]
[Authorize]
[Route("ContentTags")]
public class ContentTagsController : ControllerBase
{
    // Same value as Jellyfin.Api.Constants.InternalClaimTypes.UserId (Jellyfin.Api isn't on NuGet).
    private const string UserIdClaim = "Jellyfin-UserId";

    private const string InvalidTags = "Invalid tags: give comma-separated tag names (letters, digits and underscores).";

    private readonly ContentTagStore _store;
    private readonly ILibraryManager _libraryManager;

    /// <summary>
    /// Initializes a new instance of the <see cref="ContentTagsController"/> class.
    /// </summary>
    /// <param name="store">The tag store.</param>
    /// <param name="libraryManager">The library manager.</param>
    public ContentTagsController(ContentTagStore store, ILibraryManager libraryManager)
    {
        _store = store;
        _libraryManager = libraryManager;
    }

    private Guid UserId => Guid.Parse(User.FindFirst(UserIdClaim)?.Value
        ?? throw new InvalidOperationException("Request has no user id claim."));

    /// <summary>
    /// Lists the caller's tags with visible moment counts.
    /// </summary>
    /// <returns>The tags, sorted by name.</returns>
    [HttpGet("Tags")]
    [ProducesResponseType(StatusCodes.Status200OK)]
    public ActionResult<IReadOnlyList<TagSummaryDto>> GetTags()
    {
        var userId = UserId;
        var visible = new Dictionary<Guid, bool>();
        return _store.GetTags(userId)
            .Select(t => new TagSummaryDto
            {
                Name = t.Name,
                MomentCount = t.MomentItemIds.Count(id => IsVisible(userId, id, visible))
            })
            .ToList();
    }

    /// <summary>
    /// Lists the moments carrying a tag.
    /// </summary>
    /// <param name="name">The tag name.</param>
    /// <returns>The visible moments, sorted by video name then position.</returns>
    [HttpGet("Tags/{name}/Moments")]
    [ProducesResponseType(StatusCodes.Status200OK)]
    [ProducesResponseType(StatusCodes.Status404NotFound)]
    public ActionResult<IReadOnlyList<MomentDto>> GetMoments([FromRoute] string name)
    {
        if (!TagName.TryNormalize(name, out var tag))
        {
            return NotFound();
        }

        var userId = UserId;
        var moments = _store.GetMoments(userId, tag);
        if (moments is null)
        {
            return NotFound();
        }

        return VisibleSorted(userId, moments);
    }

    /// <summary>
    /// Lists the caller's exact tag sets with visible moment counts.
    /// </summary>
    /// <returns>The groups, sorted by their comma-joined tags.</returns>
    [HttpGet("Groups")]
    [ProducesResponseType(StatusCodes.Status200OK)]
    public ActionResult<IReadOnlyList<GroupDto>> GetGroups()
    {
        var userId = UserId;
        var visible = new Dictionary<Guid, bool>();
        return _store.GetAllMoments(userId)
            .Where(m => IsVisible(userId, m.ItemId, visible))
            .GroupBy(m => string.Join(",", m.Tags), StringComparer.Ordinal)
            .OrderBy(g => g.Key, StringComparer.Ordinal)
            .Select(g => new GroupDto { Tags = g.First().Tags, MomentCount = g.Count() })
            .ToList();
    }

    /// <summary>
    /// Lists the moments whose tags are exactly a set.
    /// </summary>
    /// <param name="tags">The tag set, comma-separated, any order or case.</param>
    /// <returns>The visible moments, sorted by video name then position.</returns>
    [HttpGet("Groups/Moments")]
    [ProducesResponseType(StatusCodes.Status200OK)]
    [ProducesResponseType(StatusCodes.Status400BadRequest)]
    [ProducesResponseType(StatusCodes.Status404NotFound)]
    public ActionResult<IReadOnlyList<MomentDto>> GetGroupMoments([FromQuery] string? tags)
    {
        if (!TryParseTagsQuery(tags, out var set))
        {
            return BadRequest(InvalidTags);
        }

        var userId = UserId;
        var moments = VisibleSorted(
            userId,
            _store.GetAllMoments(userId).Where(m => m.Tags.SequenceEqual(set, StringComparer.Ordinal)));
        return moments.Count == 0 ? NotFound() : moments;
    }

    /// <summary>
    /// Deletes one of the caller's moments with all its tags.
    /// </summary>
    /// <param name="momentId">The moment id.</param>
    /// <returns>No content.</returns>
    [HttpDelete("Moments/{momentId}")]
    [ProducesResponseType(StatusCodes.Status204NoContent)]
    [ProducesResponseType(StatusCodes.Status404NotFound)]
    public ActionResult DeleteMoment([FromRoute] long momentId)
    {
        return _store.DeleteMoment(UserId, momentId) ? NoContent() : NotFound();
    }

    /// <summary>
    /// Deletes all of the caller's moments whose tags are exactly a set, including those on hidden videos.
    /// </summary>
    /// <param name="tags">The tag set, comma-separated, any order or case.</param>
    /// <returns>No content.</returns>
    [HttpDelete("Groups")]
    [ProducesResponseType(StatusCodes.Status204NoContent)]
    [ProducesResponseType(StatusCodes.Status400BadRequest)]
    [ProducesResponseType(StatusCodes.Status404NotFound)]
    public ActionResult DeleteGroup([FromQuery] string? tags)
    {
        if (!TryParseTagsQuery(tags, out var set))
        {
            return BadRequest(InvalidTags);
        }

        return _store.DeleteGroup(UserId, set) > 0 ? NoContent() : NotFound();
    }

    /// <summary>
    /// Tags a moment in a video, creating tags as needed.
    /// </summary>
    /// <param name="request">The moment.</param>
    /// <returns>The moment with all its tags.</returns>
    [HttpPost("Moments")]
    [ProducesResponseType(StatusCodes.Status200OK)]
    [ProducesResponseType(StatusCodes.Status400BadRequest)]
    [ProducesResponseType(StatusCodes.Status404NotFound)]
    public ActionResult<MomentDto> CreateMoment([FromBody] CreateMomentRequest request)
    {
        ArgumentNullException.ThrowIfNull(request);
        if (request.Tags is null || request.Tags.Count == 0)
        {
            return BadRequest("At least one tag is required.");
        }

        if (request.PositionTicks < 0)
        {
            return BadRequest("PositionTicks must not be negative.");
        }

        var tags = new List<string>();
        foreach (var raw in request.Tags)
        {
            if (!TagName.TryNormalize(raw, out var tag))
            {
                return BadRequest($"Invalid tag name: '{raw}'. Use letters, digits and underscores, up to {TagName.MaxLength} characters.");
            }

            tags.Add(tag);
        }

        var userId = UserId;
        var item = _libraryManager.GetItemById<BaseItem>(request.ItemId, userId);
        if (item is null)
        {
            return NotFound();
        }

        return ToDto(_store.AddMoment(userId, request.ItemId, request.PositionTicks, tags), item);
    }

    /// <summary>
    /// Deletes a tag and every moment left with no tags.
    /// </summary>
    /// <param name="name">The tag name.</param>
    /// <returns>No content.</returns>
    [HttpDelete("Tags/{name}")]
    [ProducesResponseType(StatusCodes.Status204NoContent)]
    [ProducesResponseType(StatusCodes.Status404NotFound)]
    public ActionResult DeleteTag([FromRoute] string name)
    {
        if (!TagName.TryNormalize(name, out var tag) || !_store.DeleteTag(UserId, tag))
        {
            return NotFound();
        }

        return NoContent();
    }

    /// <summary>
    /// Removes a tag from a moment; the moment is deleted if no tags remain.
    /// </summary>
    /// <param name="momentId">The moment id.</param>
    /// <param name="name">The tag name.</param>
    /// <returns>No content.</returns>
    [HttpDelete("Moments/{momentId}/Tags/{name}")]
    [ProducesResponseType(StatusCodes.Status204NoContent)]
    [ProducesResponseType(StatusCodes.Status404NotFound)]
    public ActionResult RemoveTagFromMoment([FromRoute] long momentId, [FromRoute] string name)
    {
        if (!TagName.TryNormalize(name, out var tag) || !_store.RemoveTagFromMoment(UserId, momentId, tag))
        {
            return NotFound();
        }

        return NoContent();
    }

    // A repeated tags= would otherwise bind only its first value and act on the wrong group.
    private bool TryParseTagsQuery(string? tags, [NotNullWhen(true)] out IReadOnlyList<string>? set)
    {
        set = null;
        return Request.Query["tags"].Count <= 1 && TagName.TryParseSet(tags, out set);
    }

    private List<MomentDto> VisibleSorted(Guid userId, IEnumerable<StoredMoment> moments)
    {
        var items = new Dictionary<Guid, BaseItem?>();
        return moments
            .Select(m => (Moment: m, Item: Lookup(userId, m.ItemId, items)))
            .Where(x => x.Item is not null)
            .Select(x => ToDto(x.Moment, x.Item!))
            .OrderBy(d => d.ItemName, StringComparer.OrdinalIgnoreCase)
            .ThenBy(d => d.ItemId)
            .ThenBy(d => d.PositionTicks)
            .ToList();
    }

    private static MomentDto ToDto(StoredMoment moment, BaseItem item) => new()
    {
        MomentId = moment.MomentId,
        ItemId = moment.ItemId,
        ItemName = item.Name ?? string.Empty,
        PositionTicks = moment.PositionTicks,
        Tags = moment.Tags
    };

    private BaseItem? Lookup(Guid userId, Guid itemId, Dictionary<Guid, BaseItem?> cache)
    {
        if (!cache.TryGetValue(itemId, out var item))
        {
            item = _libraryManager.GetItemById<BaseItem>(itemId, userId);
            cache[itemId] = item;
        }

        return item;
    }

    private bool IsVisible(Guid userId, Guid itemId, Dictionary<Guid, bool> cache)
    {
        if (!cache.TryGetValue(itemId, out var visible))
        {
            visible = _libraryManager.GetItemById<BaseItem>(itemId, userId) is not null;
            cache[itemId] = visible;
        }

        return visible;
    }
}
