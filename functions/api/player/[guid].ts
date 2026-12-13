import { fetchXml, parseEpisodes, parseFeed } from "../../_lib/feed";
import { getDb, getSeriesFeedUrl } from "../../_lib/db";

export const onRequest: PagesFunction = async ({ request, params }) => {
  const seriesGuid = decodeURIComponent(String(params.guid));
  if (!seriesGuid) {
    return Response.json({ error: "missing series guid" }, { status: 400 });
  }
  const episodeGuid = new URL(request.url).searchParams.get("episode");
  if (!episodeGuid) {
    return Response.json({ error: "missing episode guid" }, { status: 400 });
  }

  const db = await getDb();
  const seriesFeedUrl = getSeriesFeedUrl(db, seriesGuid);
  if (!seriesFeedUrl) {
    return Response.json({ error: "series not found" }, { status: 404 });
  }

  let seriesFeed: string;
  try {
    seriesFeed = await fetchXml(seriesFeedUrl);
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    return Response.json(
      { error: `failed to fetch series feed: ${message}` },
      { status: message.startsWith("url returned") ? 502 : 500 },
    );
  }

  let episodes: Awaited<ReturnType<typeof parseEpisodes>>["episodes"];
  try {
    episodes = (await parseEpisodes(seriesFeed)).episodes;
  } catch (err) {
    return Response.json(
      {
        error: `failed to parse series feed: ${
          err instanceof Error ? err.message : String(err)
        }`,
      },
      { status: 500 },
    );
  }

  const episode = episodes.find((ep) => ep.guid === episodeGuid);
  if (!episode) {
    return Response.json({ error: "episode not found" }, { status: 404 });
  }

  try {
    const { mirrors } = await parseFeed(await fetchXml(episode.url), 0);
    return Response.json(
      { url: episode.url, title: episode.title, mirrors },
      {
        headers: {
          "Content-Type": "application/json",
          "Cache-Control": "public, max-age=60",
        },
      },
    );
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    const status = message.startsWith("url returned") ? 502 : 500;
    return Response.json({ error: message }, { status });
  }
};
