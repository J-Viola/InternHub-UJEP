import React from "react";
import { render, screen } from "@testing-library/react";
import PraxeDepartmentEntity from "./PraxeDepartmentEntity";

jest.mock("@core/Container/ContainerForEntity", () => ({ children }) => <div>{children}</div>);
jest.mock("@core/Container/Container", () => ({ children }) => <div>{children}</div>);
jest.mock("@components/core/Text/Paragraph", () => ({ children }) => <p>{children}</p>);
jest.mock("@core/Button/Button", () => () => <button />);

test("preserves numeric zero workflow label instead of treating it as missing", () => {
  render(<PraxeDepartmentEntity type="approved" entity={{ practice_id: 1, workflow_status_label: 0 }} onClick={() => {}} onView={() => {}} />);
  expect(screen.getByText("0")).toBeInTheDocument();
});

test("zobrazí červený štítek Smlouva po termínu při contract_overdue", () => {
  render(<PraxeDepartmentEntity type="approved" entity={{ practice_id: 2, workflow_status_label: "Čeká na zasmluvnění", contract_overdue: true }} onClick={() => {}} onView={() => {}} />);
  expect(screen.getByText("Smlouva po termínu")).toHaveClass("bg-red-100");
});

test("bez contract_overdue štítek Smlouva po termínu nezobrazí", () => {
  render(<PraxeDepartmentEntity type="approved" entity={{ practice_id: 3, workflow_status_label: "Čeká na zasmluvnění", contract_overdue: false }} onClick={() => {}} onView={() => {}} />);
  expect(screen.queryByText("Smlouva po termínu")).not.toBeInTheDocument();
});
