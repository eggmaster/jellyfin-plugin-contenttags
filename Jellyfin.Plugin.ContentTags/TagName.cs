using System.Diagnostics.CodeAnalysis;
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

    // \z rather than $ so a trailing newline doesn't match; explicit ASCII ranges rather than \w.
    [GeneratedRegex(@"^[A-Za-z0-9_]+\z", RegexOptions.CultureInvariant)]
    private static partial Regex ValidPattern();
}
