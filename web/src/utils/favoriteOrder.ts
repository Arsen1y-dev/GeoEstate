export type FavoritePosition = { index: number; before?: string; after?: string };

export function favoritePosition<T extends { key: string }>(items: T[], key: string, original?: string[]): FavoritePosition {
  const rank = original?.indexOf(key) ?? -1;
  if (original && rank >= 0) {
    const active = new Set(items.map(item => item.key));
    const earlier = original.slice(0, rank).filter(item => active.has(item));
    return { index: earlier.length, before: earlier[earlier.length - 1], after: original.slice(rank + 1).find(item => active.has(item)) };
  }
  const index = Math.max(0, items.findIndex(item => item.key === key));
  return { index, before: items[index - 1]?.key, after: items[index + 1]?.key };
}

export function restoreFavoriteOrder<T extends { key: string }>(items: T[], entry: T, position: FavoritePosition): T[] {
  if (items.some(item => item.key === entry.key)) return items;
  const before = items.findIndex(item => item.key === position.before);
  const after = items.findIndex(item => item.key === position.after);
  const index = after >= 0 ? after : before >= 0 ? before + 1 : Math.min(Math.max(0, position.index), items.length);
  return [...items.slice(0, index), entry, ...items.slice(index)];
}
