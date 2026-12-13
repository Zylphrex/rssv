import { createFileRoute } from "@tanstack/react-router";
import ChannelSeries from "../components/ChannelSeries";

export const Route = createFileRoute("/channel/$channelGuid")({
  component: ChannelSeries,
});
