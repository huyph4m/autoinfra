/** Snapshot undo/redo. Snapshots are plain JSON documents; identical neighbours are dropped. */
export class History<T> {
  private past: string[] = []
  private future: string[] = []
  private current: string
  constructor(
    initial: T,
    private readonly limit = 100,
  ) {
    this.current = JSON.stringify(initial)
  }

  get canUndo(): boolean {
    return this.past.length > 0
  }
  get canRedo(): boolean {
    return this.future.length > 0
  }

  /** Record the state after a change. Returns false when nothing changed. */
  push(state: T): boolean {
    const next = JSON.stringify(state)
    if (next === this.current) return false
    this.past.push(this.current)
    if (this.past.length > this.limit) this.past.shift()
    this.current = next
    this.future = []
    return true
  }

  undo(): T | null {
    const prev = this.past.pop()
    if (prev === undefined) return null
    this.future.push(this.current)
    this.current = prev
    return JSON.parse(prev) as T
  }

  redo(): T | null {
    const next = this.future.pop()
    if (next === undefined) return null
    this.past.push(this.current)
    this.current = next
    return JSON.parse(next) as T
  }

  /** Forget everything and start from ``state`` (after loading another document). */
  reset(state: T): void {
    this.past = []
    this.future = []
    this.current = JSON.stringify(state)
  }
}
