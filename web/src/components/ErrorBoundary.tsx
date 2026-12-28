import { Component, type ErrorInfo, type ReactNode } from "react";
import { t } from "../i18n";

interface Props {
  children: ReactNode;
  resetKey?: string;
}

interface State {
  error: Error | null;
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error("nanoMuse view crashed:", error, info.componentStack);
  }

  componentDidUpdate(prevProps: Props): void {
    if (this.state.error && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ error: null });
    }
  }

  render(): ReactNode {
    if (!this.state.error) return this.props.children;
    return (
      <div className="flex h-full min-h-[40vh] flex-col items-center justify-center px-6 text-center">
        <p className="text-[15px] font-medium">{t("Something went wrong")}</p>
        {this.state.error.message && (
          <p className="mt-1.5 max-w-sm break-words text-[13px] text-muted">{this.state.error.message}</p>
        )}
        <button
          type="button"
          onClick={() => this.setState({ error: null })}
          className="mt-5 rounded-full bg-fg px-5 py-2 text-[14px] font-medium text-bg"
        >
          {t("Try again")}
        </button>
      </div>
    );
  }
}
