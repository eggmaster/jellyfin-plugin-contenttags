namespace Jellyfin.Plugin.ContentTags.Tests;

public class TagNameTests
{
    [Theory]
    [InlineData("barking", "barking")]
    [InlineData("Barking", "barking")]
    [InlineData("tag_with_underscores", "tag_with_underscores")]
    [InlineData("dig2", "dig2")]
    public void TryNormalize_Valid(string input, string expected)
    {
        Assert.True(TagName.TryNormalize(input, out var normalized));
        Assert.Equal(expected, normalized);
    }

    [Theory]
    [InlineData(null)]
    [InlineData("")]
    [InlineData("has space")]
    [InlineData("émoji")]
    [InlineData("dash-ed")]
    [InlineData(" barking")]
    [InlineData("barking\n")]
    public void TryNormalize_Invalid(string? input)
    {
        Assert.False(TagName.TryNormalize(input, out _));
    }

    [Fact]
    public void TryNormalize_LengthLimit()
    {
        Assert.True(TagName.TryNormalize(new string('a', 64), out _));
        Assert.False(TagName.TryNormalize(new string('a', 65), out _));
    }

    [Theory]
    [InlineData("a,b", new[] { "a", "b" })]
    [InlineData("B,a", new[] { "a", "b" })]
    [InlineData("a,a", new[] { "a" })]
    [InlineData("barking", new[] { "barking" })]
    public void TryParseSet_NormalizesSortsAndDedupes(string csv, string[] expected)
    {
        Assert.True(TagName.TryParseSet(csv, out var tags));
        Assert.Equal(expected, tags);
    }

    [Theory]
    [InlineData(null)]
    [InlineData("")]
    [InlineData("a,,b")]
    [InlineData("a,not valid")]
    [InlineData("a+b")]
    public void TryParseSet_RejectsEmptyOrInvalid(string? csv)
    {
        Assert.False(TagName.TryParseSet(csv, out _));
    }
}
