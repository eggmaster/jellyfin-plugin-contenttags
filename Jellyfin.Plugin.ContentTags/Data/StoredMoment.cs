using System;
using System.Collections.Generic;

namespace Jellyfin.Plugin.ContentTags.Data;

/// <summary>
/// A tagged point in time in one video.
/// </summary>
/// <param name="MomentId">The moment id.</param>
/// <param name="ItemId">The video item id.</param>
/// <param name="PositionTicks">The position, in ticks.</param>
/// <param name="Tags">The moment's tag names, sorted.</param>
public sealed record StoredMoment(long MomentId, Guid ItemId, long PositionTicks, IReadOnlyList<string> Tags);
