import { createFileRoute } from "@tanstack/react-router";
import Channels from "../components/Channels";

export const Route = createFileRoute("/")({
  component: Channels,
});
