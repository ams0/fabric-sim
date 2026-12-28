// Messages between the page and the worker that runs the simulator.

export type ToWorker =
  | { type: 'start'; archive: string }
  | { type: 'request'; id: number; method: string; url: string; body?: string }
  | { type: 'connect'; id: number; url: string }
  | { type: 'send'; id: number; data: string }
  | { type: 'close'; id: number }

export type FromWorker =
  | { type: 'progress'; text: string }
  | { type: 'ready' }
  | { type: 'failed'; text: string }
  | { type: 'response'; id: number; status: number; body: string }
  | { type: 'opened'; id: number }
  | { type: 'message'; id: number; data: string }
  | { type: 'closed'; id: number }
