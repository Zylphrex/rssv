export type CastjsOptions = {
  joinpolicy?: "tab_and_origin_scoped" | "origin_scoped" | "page_scoped";
  receiver?: string;
  debug?: boolean;
};

export type CastjsSubtitle = {
  active?: boolean;
  label?: string;
  src: string;
  subtype?: string;
};

export type CastjsMetadata = {
  title?: string;
  description?: string;
  poster?: string;
  time?: number;
  paused?: boolean;
  subtitles?: CastjsSubtitle[];
};

export type CastjsInstance = {
  cast(src: string, metadata?: CastjsMetadata): Promise<void> | void;
  play(): void;
  pause(): void;
  disconnect(): void;
  available(): boolean;
  connected(): boolean;
  paused(): boolean;
  src(): string;
  state(): string;
  device(): string;
  title(): string;
  time(): number;
  duration(): number;
  on(
    event: string,
    callback: (...args: unknown[]) => void,
    context?: unknown,
  ): void;
  off(event: string, callback: (...args: unknown[]) => void): void;
};

declare global {
  interface Window {
    Castjs: new (options?: CastjsOptions) => CastjsInstance;
  }
}