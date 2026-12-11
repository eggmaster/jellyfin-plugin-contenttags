using System;
using System.Collections.Generic;

namespace Jellyfin.Plugin.ContentTags.Api;

/// <summary>
/// A tag and how many visible moments carry it.
/// </summary>
public sealed class TagSummaryDto
{
    /// <summary>Gets the tag name.</summary>
    public required string Name { get; init; }

    /// <summary>Gets the number of moments visible to the user.</summary>
    public required int MomentCount { get; init; }
}

/// <summary>
/// An exact tag set and how many visible moments carry exactly it.
/// </summary>
public sealed class GroupDto
{
    /// <summary>Gets the tag names, sorted.</summary>
    public required IReadOnlyList<string> Tags { get; init; }

    /// <summary>Gets the number of moments visible to the user.</summary>
    public required int MomentCount { get; init; }
}

/// <summary>
/// A tagged moment.
/// </summary>
public sealed class MomentDto
{
    /// <summary>Gets the moment id.</summary>
    public required long MomentId { get; init; }

    /// <summary>Gets the video item id.</summary>
    public required Guid ItemId { get; init; }

    /// <summary>Gets the video name.</summary>
    public required string ItemName { get; init; }

    /// <summary>Gets the position, in ticks.</summary>
    public required long PositionTicks { get; init; }

    /// <summary>Gets the moment's tags.</summary>
    public required IReadOnlyList<string> Tags { get; init; }
}

/// <summary>
/// Request to tag a moment.
/// </summary>
public sealed class CreateMomentRequest
{
    /// <summary>Gets or sets the video item id.</summary>
    public Guid ItemId { get; set; }

    /// <summary>Gets or sets the position, in ticks.</summary>
    public long PositionTicks { get; set; }

    /// <summary>Gets or sets the tag names (any case).</summary>
    public IReadOnlyList<string>? Tags { get; set; }
}

/// <summary>
/// Request to replace a moment's tags.
/// </summary>
public sealed class ReplaceTagsRequest
{
    /// <summary>Gets or sets the tag names (any case); at least one.</summary>
    public IReadOnlyList<string>? Tags { get; set; }
}
