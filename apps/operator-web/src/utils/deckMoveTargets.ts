import type { Coordinate3D, DeckResponse } from "../types";

export interface DeckMoveTarget {
  target: string;
  position: Coordinate3D;
}

export function getDeckMoveTargets(deck: DeckResponse | null): DeckMoveTarget[] {
  return (deck?.labware ?? []).flatMap((item) => {
    const positions = { ...item.wells, ...item.positions };
    const entries = Object.entries(positions);
    const targets = entries.length > 0
      ? entries.map(([name, position]) => ({ target: `${item.key}.${name}`, position }))
      : item.location ? [{ target: item.key, position: item.location }] : [];
    return targets.filter(({ position: { x, y, z } }) => [x, y, z].every(Number.isFinite));
  });
}
