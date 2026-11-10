using System.IO;
using Jellyfin.Plugin.ContentTags.Data;
using MediaBrowser.Common.Configuration;
using MediaBrowser.Controller;
using MediaBrowser.Controller.Plugins;
using Microsoft.Extensions.DependencyInjection;

namespace Jellyfin.Plugin.ContentTags;

/// <summary>
/// Registers the plugin's services.
/// </summary>
public class PluginServiceRegistrator : IPluginServiceRegistrator
{
    /// <summary>
    /// Gets the database path. Lives under the server data directory, not the plugin folder,
    /// because the plugin folder can carry the version in its name and is replaced on update.
    /// </summary>
    /// <param name="paths">Application paths.</param>
    /// <returns>The database file path.</returns>
    public static string GetDatabasePath(IApplicationPaths paths)
        => Path.Combine(paths.DataPath, "contenttags", "contenttags.db");

    /// <inheritdoc />
    public void RegisterServices(IServiceCollection serviceCollection, IServerApplicationHost applicationHost)
    {
        serviceCollection.AddSingleton(sp => new ContentTagStore(GetDatabasePath(sp.GetRequiredService<IApplicationPaths>())));
    }
}
