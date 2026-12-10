using System;
using System.Collections.Generic;
using System.Diagnostics.CodeAnalysis;
using System.Linq;
using System.Text.RegularExpressions;

namespace Jellyfin.Plugin.ContentTags;

/// <summary>
/// The tag-name rule: ASCII letters, digits and underscores, 1-64 characters, stored lowercase.
/// </summary>
public static partial class TagName
{
    /// <summary>
    /// Maximum tag name length.
    /// </summary>
    public const int MaxLength = 64;

    /// <summary>
    /// Validates and normalizes a tag name.
    /// </summary>
    /// <param name="input">The raw input.</param>
    /// <param name="normalized">The lowercase tag name when valid; otherwise empty.</param>
    /// <returns>Whether the input is a valid tag name.</returns>
    public static bool TryNormalize(string? input, [NotNullWhen(true)] out string? normalized)
    {
        normalized = null;
        if (string.IsNullOrEmpty(input) || input.Length > MaxLength || !ValidPattern().IsMatch(input))
        {
            return false;
        }

        normalized = input.ToLowerInvariant();
        return true;
    }

    /// <summary>
    /// Parses a comma-separated tag set: each name normalized, duplicates dropped, sorted ordinally.
    /// </summary>
    /// <param name="csv">The raw input, e.g. "B,a".</param>
    /// <param name="tags">The normalized set when valid; otherwise null.</param>
    /// <returns>Whether the input is a non-empty list of valid tag names.</returns>
    public static bool TryParseSet(string? csv, [NotNullWhen(true)] out IReadOnlyList<string>? tags)
    {
        tags = null;
        if (string.IsNullOrEmpty(csv))
        {
            return false;
        }

        var names = new SortedSet<string>(StringComparer.Ordinal);
        foreach (var part in csv.Split(','))
        {
            if (!TryNormalize(part, out var name))
            {
                return false;
            }

            names.Add(name);
        }

        tags = names.ToList();
        return true;
    }

    // \z rather than $ so a trailing newline doesn't match; explicit ASCII ranges rather than \w.
    [GeneratedRegex(@"^[A-Za-z0-9_]+\z", RegexOptions.CultureInvariant)]
    private static partial Regex ValidPattern();
}
