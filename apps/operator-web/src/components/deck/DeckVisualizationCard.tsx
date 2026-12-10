import { Component, lazy, Suspense, useMemo, useState } from "react";
import type { ComponentProps, ReactNode } from "react";
import { btn, panelTitle } from "../../theme";
import type { Coordinate3D, GantryConfig, GantryPosition } from "../../types";
import { getDeckMoveGroups, type DeckMoveTarget } from "../../utils/deckMoveTargets";
import { ConfirmDialog } from "../common/ConfirmDialog";
import DeckVisualization from "./DeckVisualization";
import "./DeckVisualizationCard.css";

const PolarDeckScene = lazy(() => import("./PolarDeckScene"));
const JOG_KEYS = new Set(["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "x", "X", "z", "Z"]);

export type DeckViewMode = "2D" | "3D";

interface Props extends ComponentProps<typeof DeckVisualization> {
  mode: DeckViewMode;
  onModeChange: (mode: DeckViewMode) => void;
  positionQuerySucceeded: boolean;
  machineZRange?: [number, number];
  originPolicy?: GantryConfig["origin_policy"];
  gantryType?: GantryConfig["gantry_type"];
  move?: {
    deck: Props["deck"];
    blockedReason: string | null;
    blockedHint?: string;
    pending: boolean;
    execute: (target: DeckMoveTarget, instrument: string) => Promise<void>;
  };
}

function liveWorkPosition(position: GantryPosition | null): Coordinate3D | null {
  if (!position?.connected || position.calibration_active) return null;
  const { work_x: x, work_y: y, work_z: z } = position;
  if (x === null || y === null || z === null) return null;
  return Number.isFinite(x) && Number.isFinite(y) && Number.isFinite(z) ? { x, y, z } : null;
}

class DeckSceneBoundary extends Component<{ children: ReactNode; fallback: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

export default function DeckVisualizationCard({
  mode,
  onModeChange,
  positionQuerySucceeded,
  machineZRange,
  originPolicy,
  gantryType,
  move,
  ...deckProps
}: Props) {
  const [moveMode, setMoveMode] = useState(false);
  const [labware, setLabware] = useState("");
  const [target, setTarget] = useState("");
  const [instrument, setInstrument] = useState("");
  const [confirmation, setConfirmation] = useState<{
    deck: Props["deck"];
    instruments: Props["instruments"];
    target: DeckMoveTarget;
    instrument: string;
  } | null>(null);
  const [message, setMessage] = useState<{ error: boolean; text: string } | null>(null);
  const { instruments } = deckProps;
  const moveDeck = move?.deck ?? null;
  const groups = useMemo(() => getDeckMoveGroups(moveDeck), [moveDeck]);
  const targets = useMemo(() => Array.from(groups.values()).flat(), [groups]);
  const instrumentNames = Object.keys(instruments ?? {});
  const showMoveControls = !!move && mode === "2D";
  const selectedLabware = groups.size === 1 ? groups.keys().next().value ?? ""
    : groups.has(labware) ? labware : "";
  const positions = groups.get(selectedLabware);
  const selectedTarget = positions?.some((entry) => entry.target === target) ? target : "";
  const selectedInstrument = instrumentNames.length === 1 ? instrumentNames[0]
    : instrumentNames.includes(instrument) ? instrument : "";
  const blockedReason = move?.blockedReason ?? (
    !targets.length ? "No deck positions available." : !instrumentNames.length ? "No instruments configured." : null
  );
  const blockedReasonLabel = move?.blockedHint ?? blockedReason;
  const moveEnabled = showMoveControls && moveMode && !blockedReason && !move?.pending;

  if (confirmation && (
    !moveEnabled || confirmation.target.target !== selectedTarget || confirmation.instrument !== selectedInstrument ||
    confirmation.deck !== moveDeck || confirmation.instruments !== instruments
  )) {
    setConfirmation(null);
  }

  const resetSelection = () => {
    setLabware("");
    setTarget("");
    setInstrument("");
    setConfirmation(null);
    setMessage(null);
  };

  const reviewMove = (nextTarget: string) => {
    if (!moveEnabled || !selectedInstrument) return;
    for (const [group, choices] of groups) {
      const entry = choices.find(({ target: name }) => name === nextTarget);
      if (!entry) continue;
      setLabware(group);
      setTarget(nextTarget);
      setMessage(null);
      setConfirmation({ deck: moveDeck, instruments, target: entry, instrument: selectedInstrument });
      break;
    }
  };

  const executeMove = async () => {
    if (!move || !moveEnabled || !confirmation || !selectedTarget || !selectedInstrument) return;
    setConfirmation(null);
    setMessage(null);
    try {
      await move.execute(confirmation.target, confirmation.instrument);
      setMessage({ error: false, text: `Move complete above ${selectedTarget}.` });
    } catch (error) {
      const detail = error instanceof Error ? error.message : String(error);
      const text = /^Calibration (needed|status unknown):/i.test(detail)
        ? "Move blocked. Check the gantry profile in Advanced."
        : detail;
      setMessage({ error: true, text });
    }
  };

  return (
    <div
      className="deck-visualization-card"
      onKeyDown={(event) => {
        // Key releases still reach Gantry Control to stop any held jog.
        if ((mode === "3D" || moveMode) && JOG_KEYS.has(event.key)) event.stopPropagation();
      }}
    >
      <div className="deck-visualization-card__header">
        <h3 style={{ ...panelTitle, margin: 0 }}>Deck Visualization</h3>
        {showMoveControls && (
          <div className="deck-visualization-card__toggle" role="group" aria-label="Deck interaction">
            {[false, true].map((selectMove) => (
              <button
                key={String(selectMove)}
                type="button"
                aria-pressed={moveMode === selectMove}
                disabled={move?.pending}
                onClick={() => {
                  if (selectMove === moveMode) return;
                  setMoveMode(selectMove);
                  resetSelection();
                }}
              >
                {selectMove ? "Move to" : "View"}
              </button>
            ))}
          </div>
        )}
        <div className="deck-visualization-card__toggle" role="group" aria-label="Deck view">
          {(["2D", "3D"] as const).map((view) => (
            <button
              key={view}
              type="button"
              aria-pressed={mode === view}
              disabled={move?.pending}
              onClick={() => {
                if (view !== mode) {
                  setMoveMode(false);
                  resetSelection();
                  onModeChange(view);
                }
              }}
            >
              {view}
            </button>
          ))}
        </div>
      </div>
      {showMoveControls && moveMode && (
        <>
          <div className="deck-visualization-card__move">
            <label>
              Instrument
              <select
                value={selectedInstrument}
                disabled={!moveEnabled}
                title={!moveEnabled ? (blockedReasonLabel ?? undefined) : undefined}
                onChange={(event) => {
                  setInstrument(event.target.value);
                  setMessage(null);
                }}
              >
                {instrumentNames.length !== 1 && <option value="">Select instrument</option>}
                {instrumentNames.map((name) => <option key={name}>{name}</option>)}
              </select>
            </label>
            <label>
              Labware
              <select
                value={selectedLabware}
                disabled={!moveEnabled}
                title={!moveEnabled ? (blockedReasonLabel ?? undefined) : undefined}
                onChange={(event) => {
                  setLabware(event.target.value);
                  setTarget("");
                  setConfirmation(null);
                  setMessage(null);
                }}
              >
                {groups.size !== 1 && <option value="">Select labware</option>}
                {Array.from(groups.keys(), (name) => <option key={name}>{name}</option>)}
              </select>
            </label>
            <label>
              Position
              <select
                value={selectedTarget}
                disabled={!moveEnabled || !selectedInstrument || !selectedLabware}
                title={!moveEnabled ? (blockedReasonLabel ?? undefined) : undefined}
                onChange={(event) => {
                  setTarget(event.target.value);
                  setMessage(null);
                }}
              >
                <option value="">Select position</option>
                {positions?.map(({ target: name, label }) => <option key={name} value={name}>{label}</option>)}
              </select>
            </label>
            <button
              type="button"
              style={btn.primary}
              disabled={!moveEnabled || !selectedTarget || !selectedInstrument}
              title={!moveEnabled ? (blockedReasonLabel ?? undefined) : undefined}
              onClick={() => reviewMove(selectedTarget)}
            >
              Review move
            </button>
          </div>
          {move?.pending ? <div role="status" className="deck-visualization-card__move-notice">Moving…</div>
            : blockedReason && !move?.blockedHint && (
              <div role="status" className="deck-visualization-card__move-notice">{blockedReason}</div>
            )}
          {!blockedReason && !selectedInstrument && (
            <div role="status" className="deck-visualization-card__move-notice">Select an instrument to choose a position.</div>
          )}
          {message && (
            <div role={message.error ? "alert" : "status"} className="deck-visualization-card__move-notice">
              {message.text}
            </div>
          )}
        </>
      )}
      <div className="deck-visualization-card__viewport">
        {mode === "2D" ? (
          <DeckVisualization
            {...deckProps}
            deck={showMoveControls && moveMode && !move?.blockedReason ? moveDeck : deckProps.deck}
            moveTargets={showMoveControls && moveMode && !move?.blockedReason ? targets : undefined}
            selectedMoveTarget={selectedTarget}
            onSelectMoveTarget={moveEnabled && selectedInstrument && !confirmation ? reviewMove : undefined}
          />
        ) : (
          <DeckSceneBoundary fallback={(
            <div className="deck-visualization-card__fallback">
              <div role="status">3D unavailable. Showing the 2D view.</div>
              <div><DeckVisualization {...deckProps} /></div>
            </div>
          )}>
            <Suspense fallback={<div className="deck-visualization-card__loading" role="status">Loading 3D view…</div>}>
              <PolarDeckScene
                {...deckProps}
                gantryPosition={positionQuerySucceeded ? liveWorkPosition(deckProps.gantryPosition) : null}
                machineZRange={machineZRange}
                originPolicy={originPolicy}
                gantryType={gantryType}
                onShow2D={() => onModeChange("2D")}
              />
            </Suspense>
          </DeckSceneBoundary>
        )}
      </div>
      {confirmation && moveEnabled && (
        <ConfirmDialog
          title="Confirm deck move"
          message={`Move ${selectedInstrument} above ${selectedTarget} at travel height? Check that the gantry path is clear.`}
          cancelLabel="No"
          confirmLabel="Yes"
          initialFocus="cancel"
          onCancel={() => setConfirmation(null)}
          onConfirm={() => void executeMove()}
        />
      )}
    </div>
  );
}
