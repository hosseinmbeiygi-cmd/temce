export interface NewsViewItem {
  title: string;
  summary: string;
  source: string;
  category: string;
}

export function filterNewsItems<T extends NewsViewItem>(
  items: readonly T[],
  category: string,
  source: string,
  query: string,
): T[] {
  const normalizedQuery = query.trim().toLocaleLowerCase();
  return items.filter((item) => {
    if (category !== "all" && item.category !== category) return false;
    if (source && item.source !== source) return false;
    if (!normalizedQuery) return true;
    return [item.title, item.summary, item.source].some((value) =>
      value.toLocaleLowerCase().includes(normalizedQuery),
    );
  });
}

export function getNewsTotalPages(items: readonly unknown[], pageSize: number): number {
  if (pageSize <= 0) return 1;
  return Math.max(1, Math.ceil(items.length / pageSize));
}

export function paginateNewsItems<T>(items: readonly T[], page: number, pageSize: number): T[] {
  if (pageSize <= 0 || items.length === 0) return [];
  const totalPages = getNewsTotalPages(items, pageSize);
  const safePage = Math.min(Math.max(1, page), totalPages);
  const start = (safePage - 1) * pageSize;
  return items.slice(start, start + pageSize);
}
