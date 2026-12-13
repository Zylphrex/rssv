export interface WebKitPlaybackTargetAvailabilityEvent extends Event {
  readonly availability: "available" | "not-available";
}

declare global {
  interface HTMLVideoElementEventMap {
    webkitplaybacktargetavailabilitychanged: WebKitPlaybackTargetAvailabilityEvent;
    webkitcurrentplaybacktargetiswirelesschanged: Event;
  }

  interface HTMLVideoElement {
    webkitShowPlaybackTargetPicker?: () => void;
    readonly webkitCurrentPlaybackTargetIsWireless?: boolean;
  }
}

declare module "react" {
  interface MediaHTMLAttributes<T> {
    "x-webkit-airplay"?: "allow" | "deny";
  }
}
