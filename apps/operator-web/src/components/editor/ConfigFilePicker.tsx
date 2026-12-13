import { useEffect, useId, useRef } from "react";
import * as theme from "../../theme";

export interface ConfigListStatus {
  loading: boolean;
  error: string | null;
  onRetry: () => void;
}

interface Props {
  /** "Gantry" | "Deck" | "Protocol" — used for labels and accessible names. */
  kind: string;
  configs: string[];
  listStatus?: ConfigListStatus;
  selectedFile: string | null;
  onSelectFile: (f: string) => void;
  onNew?: () => void;
  onDelete?: (f: string) => void;
  /** Optional line rendered under the picker (e.g. where deck edits go). */
  note?: React.ReactNode;
  deleteDisabledReason?: string | null;
}

export default function ConfigFilePicker({
  kind,
  configs,
  listStatus,
  selectedFile,
  onSelectFile,
  onNew,
  onDelete,
  note,
  deleteDisabledReason,
}: Props) {
  const statusId = useId();
  const selectRef = useRef<HTMLSelectElement>(null);
  const retryRef = useRef<HTMLButtonElement | null>(null);
  const lower = kind.toLowerCase();
  const loading = listStatus?.loading ?? false;
  const error = listStatus?.error;
  const placeholder = configs.length > 0 ? `Open ${lower} config...`
    : loading ? "Loading configs..."
      : error ? "Configs unavailable" : "No configs found";
  const value = selectedFile && configs.includes(selectedFile) ? selectedFile : "";
  const canDelete = !!onDelete && !!value && !deleteDisabledReason;

  useEffect(() => {
    if (loading || !retryRef.current) return;
    if (!error && !retryRef.current.isConnected && document.activeElement === document.body) {
      selectRef.current?.focus();
    }
    retryRef.current = null;
  }, [configs, error, loading]);

  return (
    <div style={rowStyle}>
      <label style={wrapperStyle}>
        <span style={labelStyle}>{kind} config</span>
        <select
          ref={selectRef}
          aria-label={`${kind} config`}
          aria-busy={loading}
          aria-describedby={error || loading ? statusId : undefined}
          disabled={configs.length === 0}
          value={value}
          onChange={(e) => {
            if (e.target.value) onSelectFile(e.target.value);
          }}
          style={selectStyle}
        >
          <option value="" disabled>{placeholder}</option>
          {configs.map((c) => (
            <option key={c} value={c}>{c}</option>
          ))}
        </select>
        {note && <span style={noteStyle}>{note}</span>}
      </label>
      {onNew && (
        <button type="button" onClick={onNew} style={actionBtnStyle} title={`Start an empty ${lower} config`}>
          New
        </button>
      )}
      {onDelete && (
        <button
          type="button"
          onClick={() => value && onDelete(value)}
          disabled={!canDelete}
          style={{ ...deleteBtnStyle, opacity: canDelete ? 1 : 0.5, cursor: canDelete ? "pointer" : "not-allowed" }}
          title={deleteDisabledReason ?? (value ? `Delete ${value}` : `Open a ${lower} config to delete it`)}
        >
          Delete
        </button>
      )}
      {error ? (
        <div style={{ ...theme.notice.error, flexBasis: "100%", minWidth: 0, overflowWrap: "anywhere" }}>
          <div id={statusId} role="alert">Could not load {lower} configs: {error}</div>
          <button
            type="button"
            onClick={(event) => {
              retryRef.current = event.currentTarget;
              listStatus?.onRetry();
            }}
            disabled={loading}
            aria-label={`Retry ${lower} configs`}
            style={{ ...actionBtnStyle, marginTop: 8 }}
          >
            {loading ? "Retrying..." : "Retry"}
          </button>
        </div>
      ) : loading && (
        <div id={statusId} role="status" style={{ ...noteStyle, flexBasis: "100%" }}>
          Loading {lower} configs...
        </div>
      )}
    </div>
  );
}

const rowStyle: React.CSSProperties = {
  display: "flex",
  alignItems: "end",
  gap: 8,
  flexWrap: "wrap",
  marginBottom: 12,
  minWidth: 0,
  maxWidth: "100%",
};

const wrapperStyle: React.CSSProperties = {
  display: "grid",
  gap: 4,
  minWidth: 0,
  width: "min(100%, 340px)",
  flex: "0 1 340px",
};

const labelStyle: React.CSSProperties = {
  ...theme.sectionLabel,
};

const selectStyle: React.CSSProperties = {
  ...theme.input,
  height: 34,
  padding: "0 10px",
  width: "100%",
};

const noteStyle: React.CSSProperties = {
  fontSize: 11.5,
  color: theme.color.textMuted,
  lineHeight: 1.35,
};

const actionBtnStyle: React.CSSProperties = {
  ...theme.btn.secondary,
  fontSize: 12,
  height: 34,
  padding: "0 12px",
};

const deleteBtnStyle: React.CSSProperties = {
  ...theme.btn.danger,
  fontSize: 12,
  height: 34,
  padding: "0 12px",
};
