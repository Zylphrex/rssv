import { fetchXml, parseEpisodes } from "../../_lib/feed";
import { getDb, getSeriesFeedUrl } from "../../_lib/db";

export const onRequest: PagesFunction = async ({ params }) => {
  const seriesGuid = decodeURIComponent(String(params.guid));
  if (!seriesGuid) {
    return Response.json({ error: "missing series guid" }, { status: 400 });
  }

  const db = await getDb();
  const feedUrl = getSeriesFeedUrl(db, seriesGuid);
  if (!feedUrl) {
    return Response.json({ error: "series not found" }, { status: 404 });
  }

  try {
    const xml = await fetchXml(feedUrl);
    const { title, episodes } = await parseEpisodes(xml);
    return Response.json(
      { guid: seriesGuid, title, episodes },
      {
        headers: {
          "Content-Type": "application/json",
          "Cache-Control": "public, max-age=300",
        },
      },
    );
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    const status = message.startsWith("url returned") ? 502 : 500;
    return Response.json({ error: message }, { status });
  }
};
