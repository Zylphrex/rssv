export type Channel = {
  guid: string
  title: string
  thumbnail: string
}

export type Series = {
  guid: string
  title: string
  thumbnail: string
  pub_date: string
}

export type PaginatedResult<T> = {
  items: T[]
  total: number
}

export type SeriesRequest = {
  channelGuid: string
  page: number
  pageSize: number
  search?: string
}

export type InitRequest = {
  id: number
  type: 'init'
  payload: { db: ArrayBuffer }
}

export type HandlerRequest = {
  id: number
  type: string
  payload?: unknown
}

export type WorkerRequest = InitRequest | HandlerRequest

export type WorkerResponse =
  | { id: number; status: 'success'; result?: unknown }
  | { id: number; status: 'error'; message: string }
