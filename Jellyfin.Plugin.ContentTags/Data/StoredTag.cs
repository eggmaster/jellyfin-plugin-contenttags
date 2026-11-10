using System;
using System.Collections.Generic;

namespace Jellyfin.Plugin.ContentTags.Data;

/// <summary>
/// A user's tag, with the item id of each of its moments (one entry per moment).
/// </summary>
/// <param name="Name">The tag name.</param>
/// <param name="MomentItemIds">The item id of each moment carrying the tag.</param>
public sealed record StoredTag(string Name, IReadOnlyList<Guid> MomentItemIds);
