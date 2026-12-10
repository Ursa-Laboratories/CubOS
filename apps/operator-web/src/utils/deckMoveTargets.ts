import type { Coordinate3D, DeckResponse } from "../types";

export interface DeckMoveTarget {
  target: string;
  position: Coordinate3D;
}

interface DeckMoveChoice extends DeckMoveTarget {
  label: string;
}

const byLabel = new Intl.Collator(undefined, { numeric: true });

export function getDeckMoveGroups(deck: DeckResponse | null): Map<string, DeckMoveChoice[]> {
  const groups = new Map<string, DeckMoveChoice[]>();

  for (const item of deck?.labware ?? []) {
    const positions = Object.entries({ ...item.wells, ...item.positions });
    const parentNames = new Set(positions
      .map(([name]) => name.slice(0, Math.max(0, name.lastIndexOf("."))))
      .filter(Boolean));

    const add = (group: string, choice: DeckMoveChoice) => {
      const { x, y, z } = choice.position;
      if (![x, y, z].every(Number.isFinite)) return;
      const choices = groups.get(group);
      if (choices) choices.push(choice);
      else groups.set(group, [choice]);
    };

    if (!positions.length && item.location) {
      add(item.key, { target: item.key, position: item.location, label: "Location" });
    }
    for (const [name, position] of positions) {
      const target = `${item.key}.${name}`;
      if (parentNames.has(name)) {
        add(target, { target, position, label: "Anchor" });
      } else {
        const boundary = target.lastIndexOf(".");
        add(target.slice(0, boundary), { target, position, label: target.slice(boundary + 1) });
      }
    }
  }

  for (const choices of groups.values()) {
    choices.sort((left, right) => byLabel.compare(left.label, right.label));
  }
  return groups;
}
