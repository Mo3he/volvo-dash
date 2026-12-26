import { Component, type ReactNode } from 'react'

/** Without this, an error in one page leaves the whole screen blank. */
export class Crash extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  render() {
    if (!this.state.error) return this.props.children
    return (
      <div className="banner bad">
        <span className="grow"><strong>This page stopped working.</strong> Logging is not affected. ({this.state.error.message.slice(0, 200)})</span>
        <button className="btn" onClick={() => window.location.reload()}>Reload</button>
      </div>
    )
  }
}
