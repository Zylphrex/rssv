import { createFileRoute } from "@tanstack/react-router";
import SeriesDetail from "../components/SeriesDetail";

export const Route = createFileRoute("/channel/$channelGuid_/series/$seriesGuid")({
  component: SeriesDetail,
});
