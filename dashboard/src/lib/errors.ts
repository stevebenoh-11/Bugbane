import type { ApiError } from '../api/client'

/** 404 / 501: the endpoint (or the data behind it) does not exist yet: show an empty state, not an error. */
export function isNotAvailable(error: ApiError | undefined): boolean {
  return error !== undefined && (error.status === 404 || error.status === 501)
}
