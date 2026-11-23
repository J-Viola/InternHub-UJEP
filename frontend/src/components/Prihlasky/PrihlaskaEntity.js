import React from "react";
import { Link } from "react-router-dom";
import Button from "@core/Button/Button";
import Container from "@core/Container/Container";
import ContainerForEntity from "@core/Container/ContainerForEntity";
import { canApproveStatus, canRejectStatus } from "@api/student_practice/student_practiceAPI";

export default function ApplicationEntity({ entity, onApprove, onReject, onProfile }) {
    // A-L3-04: odkaz na kartu praxe pro organizaci, garanta/učitele i admina.
    const cardPath = `/karta-praxe/${entity.student_practice_id}`;
    // B-15: akce jen pokud je state machine z daného stavu vůbec povoluje.
    const canApprove = Boolean(entity.can_approve) && canApproveStatus(entity.workflow_status);
    const canReject = Boolean(entity.can_approve) && canRejectStatus(entity.workflow_status);

    return (
        <ContainerForEntity
            id={`application-entity-${entity.student_practice_id}`}
            variant="yellow"
            property="flex flex-row items-center gap-4 w-full bg-yellow-50 border rounded-xl px-6 py-3 mt-2"
        >
            {/* Jméno studenta */}
            <Container property="flex-shrink-0 min-w-[180px]">
                {entity.student_full_name}
            </Container>
            {/* Katedra */}
            <Container property="flex-shrink-0 min-w-[200px] text-center">
                {entity.department_name}
            </Container>
            {/* Název praxe */}
            <Container property="flex-1 truncate">
                {entity.practice_title}
            </Container>
            {/* Akční tlačítka */}
            <Container property="flex flex-row items-center gap-2 ml-4">
                <Link
                    to={cardPath}
                    title={"Karta praxe"}
                    aria-label={"Karta praxe"}
                    className="px-2 py-1 rounded-lg bg-facultyCol text-white text-sm whitespace-nowrap hover:bg-gray-400 transition-colors duration-200"
                >
                    {"Karta praxe"}
                </Link>
                {canApprove && (
                    <Button
                        variant="greenSmall"
                        title={"Schválit"}
                        onClick={() => onApprove && onApprove(entity)}
                    >
                        {"Schválit"}
                    </Button>
                )}
                {canReject && (
                    <Button
                        variant="redSmall"
                        title={"Zamítnout"}
                        onClick={() => onReject && onReject(entity)}
                    >
                        {"Zamítnout"}
                    </Button>
                )}
                <Button
                    icon="user"
                    title={"Zobrazit profil"}
                    noVariant={true}
                    iconColor="text-black"
                    iconSize="28"
                    onClick={() => onProfile && onProfile(entity)}
                />
            </Container>
        </ContainerForEntity>
    );
}
