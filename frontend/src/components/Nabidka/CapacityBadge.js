import React from "react"
import Container from "@core/Container/Container"

/**
 * Štítek obsazenosti nabídky — společný pro kartu katalogu i detail nabídky.
 * Výchozí text je „X/Y obsazeno“; prefix/suffix umožní jiné znění (detail).
 */
export default function CapacityBadge({ approvedApplications = 0, availablePositions, prefix = "", suffix = "obsazeno" }) {
    if (availablePositions === undefined || availablePositions === null) {
        return null;
    }

    const approved = approvedApplications || 0;
    const isFull = approved >= availablePositions && availablePositions > 0;

    return (
        <Container
            property={`px-4 py-1.5 rounded-full font-medium text-sm shadow-sm whitespace-nowrap flex items-center gap-1.5 ${
                isFull
                    ? "bg-red-500 text-white"
                    : "bg-green-100 text-green-800 border border-green-300"
            }`}
        >
            <span>
                {prefix}{approved}/{availablePositions}{suffix ? ` ${suffix}` : ""}
            </span>
            {isFull && (
                <span className="uppercase text-xs font-bold">{"plná"}</span>
            )}
        </Container>
    )
}
