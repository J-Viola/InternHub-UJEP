import React from "react";
import { act, render, screen } from "@testing-library/react";
import Timeline from "./Timeline";
import { useApi } from "@hooks/useApi";

jest.mock("@hooks/useApi", () => ({ useApi: jest.fn() }));

describe("Timeline refresh behavior", () => {
  test("keeps loaded history visible while refreshing the same practice", async () => {
    let resolveRefresh;
    const get = jest.fn()
      .mockResolvedValueOnce({ data: [{ action_description: "Původní událost", action_date: "2026-01-01", user_name: "Student" }] })
      .mockImplementationOnce(() => new Promise((resolve) => { resolveRefresh = resolve; }));
    useApi.mockReturnValue({ get });
    const { rerender } = render(<Timeline studentPracticeId="5" currentStatus="APPLIED" refreshKey={0} />);
    expect(await screen.findByText("Původní událost")).toBeInTheDocument();

    rerender(<Timeline studentPracticeId="5" currentStatus="APPLIED" refreshKey={1} />);
    expect(screen.getByText("Původní událost")).toBeInTheDocument();
    expect(screen.queryByText("Načítání historie praxe...")).not.toBeInTheDocument();
    await act(async () => {
      resolveRefresh({ data: [{ action_description: "Aktualizovaná událost", action_date: "2026-01-02", user_name: "Student" }] });
    });
    expect(screen.getByText("Aktualizovaná událost")).toBeInTheDocument();
    expect(screen.queryByText("Původní událost")).not.toBeInTheDocument();
  });

  // WP-7 / B-16 (UC03 AC-02): historie je chronologická — nejstarší nahoře.
  test("řadí historii vzestupně podle data", async () => {
    const get = jest.fn().mockResolvedValue({
      data: [
        { action_description: "Nová událost", action_date: "2026-02-01T10:00:00Z", user_name: "Garant" },
        { action_description: "Stará událost", action_date: "2026-01-01T10:00:00Z", user_name: "Student" },
      ],
    });
    useApi.mockReturnValue({ get });
    render(<Timeline studentPracticeId="5" currentStatus="ENDED" />);

    await screen.findByText("Stará událost");
    const items = screen.getAllByText(/událost/);
    expect(items[0]).toHaveTextContent("Stará událost");
    expect(items[1]).toHaveTextContent("Nová událost");
  });
});
