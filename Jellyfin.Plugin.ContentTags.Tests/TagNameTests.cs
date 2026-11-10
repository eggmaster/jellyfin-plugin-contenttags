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
}
