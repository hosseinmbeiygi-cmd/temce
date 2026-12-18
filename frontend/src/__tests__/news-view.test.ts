import { describe, expect, it } from "vitest";
import {
  filterNewsItems,
  getNewsTotalPages,
  paginateNewsItems,
} from "@/app/news/news-view";

const items = [
  { id: "1", title: "گزارش بازار", summary: "شاخص صعود کرد", source: "منبع الف", category: "market" },
  { id: "2", title: "افزایش سرمایه", summary: "اطلاعیه شرکت", source: "منبع ب", category: "companies" },
  { id: "3", title: "نرخ بهره", summary: "تصمیم اقتصادی", source: "منبع الف", category: "economic" },
];

describe("news view helpers", () => {
  it("filters by category, source, and text without changing the source array", () => {
    const result = filterNewsItems(items, "companies", "منبع ب", "سرمایه");

    expect(result.map((item) => item.id)).toEqual(["2"]);
    expect(items).toHaveLength(3);
  });

  it("paginates the filtered list and clamps an out-of-range page", () => {
    const rows = Array.from({ length: 41 }, (_, index) => ({ id: String(index + 1) }));

    expect(getNewsTotalPages(rows, 20)).toBe(3);
    expect(paginateNewsItems(rows, 2, 20).map((row) => row.id)).toEqual(
      Array.from({ length: 20 }, (_, index) => String(index + 21)),
    );
    expect(paginateNewsItems(rows, 99, 20).map((row) => row.id)).toEqual(["41"]);
  });

  it("keeps the empty state at one page", () => {
    expect(getNewsTotalPages([], 20)).toBe(1);
    expect(paginateNewsItems([], 1, 20)).toEqual([]);
  });
});
