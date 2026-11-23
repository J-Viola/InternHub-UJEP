import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import PrihlaskaEntity from "./PrihlaskaEntity";

const baseEntity = {
    student_practice_id: 5,
    student_full_name: "Jan Novák",
    department_name: "Katedra informatiky",
    practice_title: "Praxe ve firmě",
    can_approve: true,
};

const renderEntity = (entityOverrides = {}, handlers = {}) => render(
    <MemoryRouter>
        <PrihlaskaEntity
            entity={{ ...baseEntity, ...entityOverrides }}
            onApprove={handlers.onApprove}
            onReject={handlers.onReject}
            onProfile={handlers.onProfile}
        />
    </MemoryRouter>
);

describe("PrihlaskaEntity", () => {
    test("obsahuje odkaz Karta praxe na detail přihlášky", () => {
        renderEntity();
        const link = screen.getByRole("link", { name: "Karta praxe" });
        expect(link).toHaveAttribute("href", "/karta-praxe/5");
    });

    test("ve stavu APPLIED nabízí Schválit i Zamítnout", () => {
        renderEntity({ workflow_status: "APPLIED" });
        expect(screen.getByRole("button", { name: "Schválit" })).toBeInTheDocument();
        expect(screen.getByRole("button", { name: "Zamítnout" })).toBeInTheDocument();
    });

    test("ve stavu CONTENT_APPROVED nabízí jen Zamítnout", () => {
        renderEntity({ workflow_status: "CONTENT_APPROVED" });
        expect(screen.queryByRole("button", { name: "Schválit" })).not.toBeInTheDocument();
        expect(screen.getByRole("button", { name: "Zamítnout" })).toBeInTheDocument();
    });

    test.each(["CONTRACTED", "ENDED"])("ve stavu %s nenabízí Zamítnout ani Schválit", (workflowStatus) => {
        renderEntity({ workflow_status: workflowStatus });
        expect(screen.queryByRole("button", { name: "Zamítnout" })).not.toBeInTheDocument();
        expect(screen.queryByRole("button", { name: "Schválit" })).not.toBeInTheDocument();
    });

    test("bez can_approve se akční tlačítka nezobrazí, odkaz na kartu zůstává", () => {
        renderEntity({ workflow_status: "APPLIED", can_approve: false });
        expect(screen.queryByRole("button", { name: "Schválit" })).not.toBeInTheDocument();
        expect(screen.queryByRole("button", { name: "Zamítnout" })).not.toBeInTheDocument();
        expect(screen.getByRole("link", { name: "Karta praxe" })).toBeInTheDocument();
    });

    test("Schválit a Zamítnout volají předané handlery", () => {
        const onApprove = jest.fn();
        const onReject = jest.fn();
        renderEntity({ workflow_status: "APPLIED" }, { onApprove, onReject });

        fireEvent.click(screen.getByRole("button", { name: "Schválit" }));
        expect(onApprove).toHaveBeenCalledTimes(1);

        fireEvent.click(screen.getByRole("button", { name: "Zamítnout" }));
        expect(onReject).toHaveBeenCalledTimes(1);
    });
});
