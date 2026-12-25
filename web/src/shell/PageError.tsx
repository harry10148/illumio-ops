// A page whose program fails while it draws: that page says so, and the frame around it (the menu, the session) stays.
// Without it React takes the whole console down to a blank page.
import { Component, type ReactNode } from "react";

import { t } from "../i18n";

interface Props { /** a new page (another address) is drawn again from the start */ place: string; children: ReactNode }
interface State { failed: boolean; place: string }

export class PageError extends Component<Props, State> {
  state: State = { failed: false, place: this.props.place };

  static getDerivedStateFromError(): Partial<State> {
    return { failed: true };
  }

  static getDerivedStateFromProps(props: Props, state: State): Partial<State> | null {
    return props.place !== state.place ? { failed: false, place: props.place } : null;
  }

  componentDidCatch(error: unknown): void {
    console.error("page failed", error);  // the browser's console: what a support request asks for
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <section className="page" data-role="page-error">
        <h1>{t("page_error_title")}</h1>
        <p className="form-error" role="alert">{t("page_error_text")}</p>
        <p><button type="button" className="btn-primary" onClick={() => window.location.reload()}>{t("page_error_reload")}</button></p>
      </section>
    );
  }
}
