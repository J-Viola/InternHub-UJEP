import React, { useState, useEffect, useMemo, useRef } from "react";
import Container from "@core/Container/Container";
import Headings from "@core/Text/Headings";
import BackButton from "@core/Button/BackButton";
import Paragraph from "@core/Text/Paragraph";
import PopUpCon from "@core/Container/PopUpCon";
import { useNabidkaAPI } from "@api/nabidka/nabidkaAPI";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import PraxeDepartmentEntity from "@components/Praxe/PraxeDepartmentEntity";
import { useUser } from "@hooks/UserProvider";
import { useMessage } from "@hooks/MessageContext";
import { useApi } from "@hooks/useApi";
import { useSubjectAPI } from "@api/subject/subjectAPI";
import { getStateLabel } from "@core/StateBadge/StateBadge";

import getApiErrorMessage from "@utils/apiErrorUtils";
import usePolling, { POLLING_INTERVAL_MS } from "@hooks/usePolling";

// Číselná mapa StateBadge obsahuje všech 14 stavů StudentPractice, nikoli stavy nabídek.
const exportWorkflowStates = Array.from({ length: 14 }, (_, value) => value);

// R-06: sloupce exportu převzaté z backend/api/export_service.py (klíč, česká hlavička).
// Pořadí odpovídá definici na backendu; BDD „termín“ = start_date + end_date.
const exportColumnDefs = [
    ["student_practice_id", "ID přihlášky"],
    ["student", "Student"],
    ["student_email", "Email studenta"],
    ["practice_title", "Praxe"],
    ["organization", "Organizace"],
    ["subject", "Obor / Předmět"],
    ["workflow_state", "Stav"],
    ["application_date", "Datum přihlášky"],
    ["start_date", "Termín od"],
    ["end_date", "Termín do"],
    ["hours_completed", "Dokončené hodiny"],
    ["garant", "Garant"],
    ["academic_year", "Akademický rok"],
];

// UI: BDD „termín“ je jeden výběr pro dvojici start_date + end_date.
const exportColumnOptions = [];
exportColumnDefs.forEach(([key, label]) => {
    if (key === "end_date") return;
    if (key === "start_date") {
        exportColumnOptions.push({ key: "termin", label: "Termín", columns: ["start_date", "end_date"] });
        return;
    }
    exportColumnOptions.push({ key, label, columns: [key] });
});


// PracticeWorkflowState.CONTENT_REJECTED = 2 (backend/practices/models.py).
const CONTENT_REJECTED = 2;

// Export může přijít jako Blob i pro chybovou odpověď — přečti tělo jako JSON.
const parseBlobPayload = async (data) => {
    if (!data || typeof data.text !== "function") return null;
    try {
        return JSON.parse(await data.text());
    } catch {
        return null;
    }
};

const riskStyles = {
    APPROVAL_STALLED: { label: () => "Zdlouhavé schvalování", classes: 'bg-amber-100 text-amber-900 border-amber-300' },
    ENDED_NO_CREDIT: {
        label: (stats) => `Ukončeno bez zápočtu déle než ${stats.credit_alert_days} dní`,
        classes: 'bg-orange-100 text-orange-900 border-orange-300',
    },
    OVERDUE_END: { label: () => "Po termínu ukončení", classes: 'bg-red-100 text-red-900 border-red-300' },
    MISSING_DOCUMENTS: { label: () => "Chybějící dokumenty / smlouva", classes: 'bg-amber-50 text-amber-900 border-amber-300' },
};
const neutralRiskStyle = { label: () => "Jiné upozornění", classes: 'bg-gray-100 text-gray-800 border-gray-300' };

// Akademický rok začíná 1. 9.; hodnota selectu je počáteční rok (2025 = 2025/2026).
const currentAcademicYearStart = () => {
    const now = new Date();
    return now.getMonth() >= 8 ? now.getFullYear() : now.getFullYear() - 1;
};

export default function SpravaStaziPage() {
    const [searchParams] = useSearchParams();
    const [approved, setApproved] = useState([]);
    const [toApprove, setToApprove] = useState([]);
    const [activeOffers, setActiveOffers] = useState([]);
    const [stats, setStats] = useState(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState(null);
    const nabidkaAPI = useNabidkaAPI();
    const navigate = useNavigate();
    const [showPop, setPop] = useState(false);
    const [selectedEntity, setSelectedEntity] = useState(null);
    const { user } = useUser();
    const { addMessage } = useMessage();
    const api = useApi();
    const subjectAPI = useSubjectAPI();
    const [exportFilters, setExportFilters] = useState({ academic_year: '', workflow_state: '', subject_id: '', institution: '' });
    const [exportFormat, setExportFormat] = useState('xlsx');
    const [exportColumns, setExportColumns] = useState(() => exportColumnDefs.map(([key]) => key));
    const [columnsError, setColumnsError] = useState(null);
    const [subjects, setSubjects] = useState([]);
    const [subjectsLoading, setSubjectsLoading] = useState(true);
    const [subjectsError, setSubjectsError] = useState(false);
    // C-01 FE: zamítnutí inzerátu s povinným důvodem.
    const [rejectPop, setRejectPop] = useState(false);
    const [rejectReason, setRejectReason] = useState('');
    const [rejectError, setRejectError] = useState(null);

    const activeFilter = searchParams.get("state") || "ALL";

    // silent = polling/focus refresh: nesmí přepnout stránku do stavu načítání ani smazat data.
    const fetchData = async ({ silent = false } = {}) => {
        if (!silent) {
            setLoading(true);
            setError(null);
        }
        try {
            const res = user.isAdmin()
                ? await nabidkaAPI.getAdminPractices()
                : await nabidkaAPI.getNabidkyByUserDepartment();
            setApproved(res.approved_practices || []);
            setToApprove(res.to_approve_practices || []);
            // FE-004: schválené (automaticky aktivované) nabídky zůstávají viditelné.
            setActiveOffers(res.active_offers || []);
            // DK-09: úspěšný tichý refresh vyléčí i chybu z předchozího načtení.
            setError(null);

            try {
                const statsRes = await api.get('/dashboard/stats/');
                setStats(statsRes.data);
            } catch (sErr) {
                console.error("Chyba při načítání statistik dashboardu:", sErr);
            }
        } catch {
            if (!silent) {
                setError("Nepodařilo se načíst stáže. Zkuste to prosím znovu.");
                setApproved([]);
                setToApprove([]);
                setActiveOffers([]);
            }
        } finally {
            if (!silent) setLoading(false);
        }
    };

    const handleExport = async (format) => {
        try {
            const params = { format, columns: exportColumns.join(',') };
            Object.entries(exportFilters).forEach(([key, value]) => {
                const trimmed = value.trim();
                if (trimmed) params[key] = trimmed;
            });
            const response = await api.get('/export-data/', {
                params,
                responseType: 'blob',
            });

            // HTTP 202 → async export se zpracovává.
            // Nestahujeme blob, jen informujeme; download přijde notifikací EXPORT_READY.
            // Zprávu bere z pole `message` (BDD UC10), jinak použije stejný text.
            if (response.status === 202) {
                const payload = await parseBlobPayload(response.data);
                addMessage(payload?.message || "Export se zpracovává. Budete notifikováni po dokončení.", 'I');
                return;
            }

            // Obranná větev: někteří BE vrací 200 s JSON tělem pro async export
            // (transitional stav). Nestahujme poškozený soubor — JSON detekujeme
            // podle content-type a přítomnosti export_id/task_id.
            const contentType = response.headers?.['content-type'] || '';
            if (contentType.includes('application/json')) {
                const payload = await parseBlobPayload(response.data);
                if (payload && (payload.export_id || payload.task_id)) {
                    addMessage(payload.message || "Export se zpracovává. Budete notifikováni po dokončení.", 'I');
                    return;
                }
            }

            // Create a download link from the blob response
            const blob = new Blob([response.data]);
            const url = window.URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = `praxe_export.${format}`;
            document.body.appendChild(a);
            a.click();
            a.remove();
            window.URL.revokeObjectURL(url);
            addMessage(`Export ${format.toUpperCase()} byl úspěšně vygenerován.`, 'S');
        } catch (err) {
            // A-L5-05 / H-09: chybová odpověď exportu přichází jako Blob — přečti `detail`.
            const payload = await parseBlobPayload(err?.response?.data);
            if (typeof payload?.detail === 'string' && payload.detail) {
                addMessage(payload.detail, 'E');
                return;
            }
            addMessage(getApiErrorMessage(err, "Něco se pokazilo"), 'E');
        }
    };

    const toggleColumn = (option) => {
        setColumnsError(null);
        setExportColumns((current) => {
            const allSelected = option.columns.every((key) => current.includes(key));
            const next = allSelected
                ? current.filter((key) => !option.columns.includes(key))
                : [...current, ...option.columns];
            // Pořadí klíčů drž podle definice backendu.
            return exportColumnDefs.map(([key]) => key).filter((key) => next.includes(key));
        });
    };

    const handleExportSubmit = (event) => {
        event.preventDefault();
        if (exportColumns.length === 0) {
            setColumnsError("Vyberte alespoň jeden sloupec.");
            return;
        }
        setColumnsError(null);
        handleExport(exportFormat);
    };

    const handleApprove = async () => {
        if (!selectedEntity) return;
        try {
            await nabidkaAPI.changeStatus(selectedEntity.practice_id, { "approval_status": 1 });
            addMessage("Nabídka byla schválena", "S");
            setPop(false);
            setSelectedEntity(null);
            fetchData();
        } catch (error) {
            addMessage(getApiErrorMessage(error, "Něco se pokazilo"), "E");
            setPop(false);
            setSelectedEntity(null);
        }
    };

    const resetRejectDialog = () => {
        setRejectPop(false);
        setRejectReason('');
        setRejectError(null);
    };

    // C-01 FE/A-L1-02: zamítnutí inzerátu vyžaduje důvod a jde přes state machine.
    const handleRejectStart = () => {
        setPop(false);
        setRejectReason('');
        setRejectError(null);
        setRejectPop(true);
    };

    const handleReject = async () => {
        if (!selectedEntity) return;
        const reason = rejectReason.trim();
        if (!reason) {
            setRejectError("Důvod zamítnutí je povinný.");
            return;
        }
        try {
            await nabidkaAPI.transitionPractice(selectedEntity.practice_id, CONTENT_REJECTED, reason);
            addMessage("Nabídka byla zamítnuta", "S");
            resetRejectDialog();
            setSelectedEntity(null);
            fetchData();
        } catch (error) {
            addMessage(getApiErrorMessage(error, "Něco se pokazilo"), "E");
            resetRejectDialog();
            setSelectedEntity(null);
        }
    };

    const handleClosePop = () => {
        setPop(false);
        setSelectedEntity(null);
    };

    useEffect(() => {
        fetchData();
        let cancelled = false;
        const loadSubjects = async () => {
            try {
                const result = user.isAdmin()
                    ? await subjectAPI.getAllSubjects()
                    : await subjectAPI.getDepartmentSubjects();
                if (!cancelled) setSubjects(Array.isArray(result) ? result : result.results || []);
            } catch {
                if (!cancelled) setSubjectsError(true);
            } finally {
                if (!cancelled) setSubjectsLoading(false);
            }
        };
        loadSubjects();
        return () => { cancelled = true; };
    }, []);

    // DK-09: dashboard se sám obnovuje (polling + návrat na kartu), bez načítacího bloku.
    usePolling(() => fetchData({ silent: true }), POLLING_INTERVAL_MS);

    useEffect(() => {
        const refreshWhenVisible = () => {
            if (document.visibilityState === "visible") fetchData({ silent: true });
        };
        window.addEventListener("focus", refreshWhenVisible);
        document.addEventListener("visibilitychange", refreshWhenVisible);
        return () => {
            window.removeEventListener("focus", refreshWhenVisible);
            document.removeEventListener("visibilitychange", refreshWhenVisible);
        };
    }, []);

    const handleView = (type, entity) => {
        if (type === "approved_practices") {
            navigate(`/karta-praxe/${entity.student_practice_id}`)
        }
        if (type === "to_approve_practices" || type === "active_offers") {
            navigate(`/nabidka/${entity.practice_id}`)
        }
    }

    const handleClick = (type, entity = null) => {
        if (type === "to_approve_practices") {
            setSelectedEntity(entity);
            setPop(true);
        }
        if (type === "approved_practices") {
            navigate(`/students/${entity?.practice_id}`);
        }
    };

    // ID rizikových přihlášek přicházejí ve statistikách; seznam je používá pro filtr.
    const atRiskIds = useMemo(
        () => new Set((stats?.at_risk_items || []).map((item) => item.student_practice_id)),
        [stats]
    );

    // Filter approved practices based on URL state param
    const filteredApproved = useMemo(() => {
        if (activeFilter === "ALL") return approved;
        if (activeFilter === "AT_RISK") {
            return approved.filter((e) => atRiskIds.has(e.student_practice_id));
        }
        if (activeFilter === "CONTRACT_PENDING") {
            return approved.filter((e) => e.workflow_state === "AWAITING_CONTRACT");
        }
        return approved.filter((e) => e.workflow_state === activeFilter);
    }, [approved, activeFilter, atRiskIds]);

    // Eskalace (SMLOUVA_PO_TERMINU): příznak počítá backend podle SystemSettings.
    const escalatedPractices = useMemo(() => {
        return approved.filter((e) => e.contract_overdue === true);
    }, [approved]);

    const setFilter = (filter) => {
        if (filter === "ALL") {
            navigate('/sprava-stazi');
        } else {
            navigate(`/sprava-stazi?state=${filter}`);
        }
    };

    const filterTabs = [
        { key: "ALL", label: "Všechny" },
        { key: "STARTED", label: "Probíhá" },
        { key: "AWAITING_DOCUMENTS", label: "Čeká na dokumenty" },
        { key: "CONTRACT_PENDING", label: "Čeká na zasmluvnění" },
        { key: "AT_RISK", label: "Rizikové" },
    ];

    return(
        <>
            <BackButton/>

            {/* Dashboard Stats & Export Toolbar */}
            <Container property={"flex flex-col md:flex-row items-center justify-between mb-6 mt-4 gap-4"}>
                <Headings sizeTag={"h2"} property={"text-2xl font-bold"}>
                    {"Praxe katedry"}
                </Headings>

            </Container>

            <form aria-label={"Filtry exportu"} onSubmit={handleExportSubmit} className="mb-6 rounded-lg border border-gray-200 bg-white p-4">
                <fieldset>
                    <legend className="text-sm font-semibold text-gray-900">{"Filtry exportu"}</legend>
                    <p className="mt-1 mb-3 text-xs text-gray-600">{"Filtry platí pouze pro export. Prázdná pole výběr neomezují."}</p>
                    <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
                        <label className="text-xs font-medium text-gray-700" htmlFor="export-academic-year">
                            {"Akademický rok"}
                            <select id="export-academic-year" name="academic_year" value={exportFilters.academic_year}
                                onChange={(event) => setExportFilters({ ...exportFilters, academic_year: event.target.value })}
                                className="mt-1 block w-full rounded-md border border-gray-300 bg-white p-2 text-sm focus-visible:outline-blue-600">
                                <option value="">{"Všechny akademické roky"}</option>
                                {Array.from({ length: currentAcademicYearStart() - 2023 + 2 }, (_, index) => 2023 + index).map((year) => (
                                    <option key={year} value={String(year)}>{`${year}/${year + 1}`}</option>
                                ))}
                            </select>
                        </label>
                        <label className="text-xs font-medium text-gray-700" htmlFor="export-state">
                            {"Stav praxe"}
                            <select id="export-state" name="workflow_state" value={exportFilters.workflow_state}
                                onChange={(event) => setExportFilters({ ...exportFilters, workflow_state: event.target.value })}
                                className="mt-1 block w-full rounded-md border border-gray-300 bg-white p-2 text-sm focus-visible:outline-blue-600">
                                <option value="">{"Všechny stavy"}</option>
                                {exportWorkflowStates.map((state) => <option key={state} value={state}>{getStateLabel(state)}</option>)}
                            </select>
                        </label>
                        <label className="text-xs font-medium text-gray-700" htmlFor="export-subject">
                            {"Předmět"}
                            <select id="export-subject" name="subject_id" value={exportFilters.subject_id} disabled={subjectsLoading || subjectsError}
                                aria-describedby={subjectsError ? 'export-subject-error' : undefined}
                                onChange={(event) => setExportFilters({ ...exportFilters, subject_id: event.target.value })}
                                className="mt-1 block w-full rounded-md border border-gray-300 bg-white p-2 text-sm focus-visible:outline-blue-600 disabled:bg-gray-100">
                                <option value="">{subjectsLoading ? "Načítání předmětů…" : "Všechny předměty"}</option>
                                {subjects.map((subject) => <option key={subject.subject_id} value={subject.subject_id}>{subject.subject_name}</option>)}
                            </select>
                        </label>
                        <label className="text-xs font-medium text-gray-700" htmlFor="export-institution">
                            {"Instituce"}
                            <input id="export-institution" name="institution" type="text" value={exportFilters.institution}
                                placeholder={"Část názvu firmy"}
                                onChange={(event) => setExportFilters({ ...exportFilters, institution: event.target.value })}
                                className="mt-1 block w-full rounded-md border border-gray-300 p-2 text-sm focus-visible:outline-blue-600" />
                        </label>
                    </div>
                    {subjectsError && <p id="export-subject-error" role="status" className="mt-2 text-xs text-red-700">{"Předměty se nepodařilo načíst. Export je dostupný bez filtru předmětu."}</p>}
                </fieldset>
                <fieldset className="mt-3">
                    <legend className="text-sm font-semibold text-gray-900">{"Sloupce exportu"}</legend>
                    <p className="mt-1 mb-2 text-xs text-gray-600">{"Vyberte sloupce, které se mají exportovat."}</p>
                    <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-1">
                        {exportColumnOptions.map((option) => (
                            <label key={option.key} className="flex items-center gap-2 text-xs text-gray-700">
                                <input
                                    type="checkbox"
                                    checked={option.columns.every((key) => exportColumns.includes(key))}
                                    onChange={() => toggleColumn(option)}
                                    className="rounded border-gray-300 text-blue-600 focus-visible:outline-blue-600"
                                />
                                {option.label}
                            </label>
                        ))}
                    </div>
                    {columnsError && <p role="alert" className="mt-2 text-xs text-red-700">{columnsError}</p>}
                </fieldset>
                <div className="mt-3 flex flex-wrap items-end justify-end gap-2">
                    <label className="text-xs font-medium text-gray-700" htmlFor="export-format">
                        {"Formát"}
                        <select id="export-format" name="format" value={exportFormat}
                            onChange={(event) => setExportFormat(event.target.value)}
                            className="mt-1 block w-full rounded-md border border-gray-300 bg-white p-2 text-sm focus-visible:outline-blue-600">
                            <option value="xlsx">{"XLSX"}</option>
                            <option value="csv">{"CSV"}</option>
                        </select>
                    </label>
                    <button
                        type="submit"
                        className="bg-green-600 hover:bg-green-700 text-white text-xs px-3 py-2 rounded-md font-medium transition-colors"
                    >
                        {"Exportovat"}
                    </button>
                </div>
            </form>

            {/* Dashboard KPI Cards */}
            {stats && (
                <div className="grid grid-cols-2 md:grid-cols-5 gap-4 mb-6">
                    <div
                        className={`bg-white p-4 rounded-lg shadow-sm border cursor-pointer hover:shadow-md transition-shadow ${activeFilter === "ALL" ? 'ring-2 ring-blue-400 border-blue-400' : 'border-gray-100'}`}
                        onClick={() => setFilter('ALL')}
                    >
                        <p className="text-xs text-gray-500 font-medium">Aktivní přihlášky</p>
                        <p className="text-2xl font-bold text-blue-600">{stats.total_active}</p>
                    </div>
                    <div
                        className={`bg-white p-4 rounded-lg shadow-sm border cursor-pointer hover:shadow-md transition-shadow ${activeFilter === "STARTED" ? 'ring-2 ring-green-400 border-green-400' : 'border-gray-100'}`}
                        onClick={() => setFilter('STARTED')}
                    >
                        <p className="text-xs text-gray-500 font-medium">Probíhá (STARTED)</p>
                        <p className="text-2xl font-bold text-green-600">{stats.state_counts?.STARTED || 0}</p>
                    </div>
                    <div
                        className={`bg-white p-4 rounded-lg shadow-sm border cursor-pointer hover:shadow-md transition-shadow ${activeFilter === "AWAITING_DOCUMENTS" ? 'ring-2 ring-amber-400 border-amber-400' : 'border-gray-100'}`}
                        onClick={() => setFilter('AWAITING_DOCUMENTS')}
                    >
                        <p className="text-xs text-gray-500 font-medium">Čeká na dokumenty</p>
                        <p className="text-2xl font-bold text-amber-600">{stats.state_counts?.AWAITING_DOCUMENTS || 0}</p>
                    </div>
                    <div
                        className={`bg-white p-4 rounded-lg shadow-sm border cursor-pointer hover:shadow-md transition-shadow ${activeFilter === "CONTRACT_PENDING" ? 'ring-2 ring-orange-400 border-orange-400' : 'border-gray-100'}`}
                        onClick={() => setFilter('CONTRACT_PENDING')}
                    >
                        <p className="text-xs text-gray-500 font-medium">Čeká na zasmluvnění</p>
                        <p className="text-2xl font-bold text-orange-600">{stats.contract_pending_count || 0}</p>
                    </div>
                    <div
                        className={`bg-white p-4 rounded-lg shadow-sm border cursor-pointer hover:shadow-md transition-shadow ${activeFilter === "AT_RISK" ? 'ring-2 ring-red-400 border-red-400' : 'border-red-200 bg-red-50'}`}
                        onClick={() => setFilter('AT_RISK')}
                    >
                        <p className="text-xs text-red-600 font-medium">Rizikové praxe (At Risk)</p>
                        <p className="text-2xl font-bold text-red-600">{stats.at_risk_count}</p>
                    </div>
                </div>
            )}

            {/* Počty podle stavu (TC-09-01) — každá položka nastaví filtr seznamu. */}
            {stats && stats.state_counts && (
                <section aria-labelledby="state-counts-heading" className="mb-6">
                    <h3 id="state-counts-heading" className="text-sm font-semibold text-gray-900 mb-2">
                        {"Počty podle stavu"}
                    </h3>
                    <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-2">
                        {Object.entries(stats.state_counts).map(([state, count]) => (
                            <button
                                key={state}
                                type="button"
                                onClick={() => setFilter(state)}
                                aria-pressed={activeFilter === state}
                                className={`flex items-center justify-between gap-2 px-3 py-2 rounded-lg border text-left text-xs transition-colors ${
                                    activeFilter === state
                                        ? 'bg-blue-50 border-blue-400 text-blue-900'
                                        : 'bg-white border-gray-200 text-gray-800 hover:bg-gray-50'
                                }`}
                            >
                                <span>{getStateLabel(state)}</span>
                                <span className="font-semibold shrink-0">{count}</span>
                            </button>
                        ))}
                    </div>
                </section>
            )}

            {/* At Risk Alert Panel */}
            {stats && stats.at_risk_items && stats.at_risk_items.length > 0 && (
                <section aria-labelledby="at-risk-heading" className="mb-6 bg-red-50 border border-red-200 rounded-lg p-4">
                    <h3 id="at-risk-heading" className="text-sm font-bold text-red-900 mb-2">
                        <span aria-hidden="true">⚠ </span>{"Praxe vyžadující pozornost"}
                    </h3>
                    {stats.at_risk_count > stats.at_risk_items.length && (
                        <p className="text-xs text-gray-700 mb-3">
                            {`Zobrazeno ${stats.at_risk_items.length} z ${stats.at_risk_count}`}
                        </p>
                    )}
                    {/* Posuvná oblast musí být dostupná i z klávesnice. */}
                    {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex */}
                    <ul aria-label={"Praxe vyžadující pozornost"} tabIndex={0} className="space-y-2 max-h-64 overflow-y-auto rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600">
                        {stats.at_risk_items.map((item) => {
                            const style = Object.prototype.hasOwnProperty.call(riskStyles, item.risk_type)
                                ? riskStyles[item.risk_type] : neutralRiskStyle;
                            return (
                                <li key={item.student_practice_id}>
                                    <Link
                                        to={`/karta-praxe/${item.student_practice_id}`}
                                        className="flex flex-col sm:flex-row sm:justify-between sm:items-center gap-2 bg-white p-3 rounded text-sm text-gray-900 border border-gray-200 hover:bg-gray-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
                                    >
                                        <div className="min-w-0 break-words">
                                            <span className="font-semibold">{item.student_name}</span> — {item.practice_title} ({item.employer_name})
                                            <p className="text-xs text-gray-700 mt-1">{item.risk_reason}</p>
                                        </div>
                                        <span className={`self-start sm:self-center shrink-0 inline-flex items-center gap-1 px-2 py-1 border rounded text-xs font-semibold ${style.classes}`}>
                                            <span aria-hidden="true">{style === neutralRiskStyle ? 'ⓘ' : '⚠'}</span>
                                            {style.label(stats)}
                                        </span>
                                    </Link>
                                </li>
                            );
                        })}
                    </ul>
                </section>
            )}

            {/* Contract Pending Escalation Panel — příznak contract_overdue z backendu */}
            {escalatedPractices.length > 0 && (
                <div className="mb-6 bg-orange-50 border border-orange-200 rounded-lg p-4">
                    <h4 className="text-sm font-bold text-orange-800 mb-2">
                        {stats?.contract_overdue_days
                            ? `⏳ Praxe čekající na smlouvu déle než ${stats.contract_overdue_days} dní:`
                            : "⏳ Praxe čekající na smlouvu po termínu:"}
                    </h4>
                    <div className="space-y-2 max-h-48 overflow-y-auto">
                        {escalatedPractices.map((item) => (
                            <div key={item.student_practice_id} className="flex justify-between items-center bg-white p-2 rounded text-xs border border-orange-100">
                                <div>
                                    <span className="font-semibold">{item.student_full_name || "N/A"}</span> — {item.practice_title || item.title || "N/A"}
                                </div>
                                <span className="px-2 py-0.5 bg-red-100 text-red-800 border border-red-200 rounded font-medium">
                                    {"Smlouva po termínu"}
                                </span>
                            </div>
                        ))}
                    </div>
                    <p className="text-xs text-orange-700 mt-2">
                        {stats?.contract_overdue_days
                            ? `Tato praxe čeká na zasmluvnění déle než ${stats.contract_overdue_days} dní. Doporučujeme urychleně kontaktovat studenta nebo zaměstnavatele.`
                            : "Tato praxe čeká na zasmluvnění po termínu. Doporučujeme urychleně kontaktovat studenta nebo zaměstnavatele."}
                    </p>
                </div>
            )}

            {/* Filter Tabs */}
            <div className="flex flex-wrap gap-2 mb-6">
                {filterTabs.map((tab) => (
                    <button
                        key={tab.key}
                        onClick={() => setFilter(tab.key)}
                        className={`px-4 py-2 rounded-full text-sm font-medium transition-colors ${
                            activeFilter === tab.key
                                ? 'bg-blue-600 text-white shadow-md'
                                : 'bg-gray-100 text-gray-700 hover:bg-gray-200'
                        }`}
                    >
                        {tab.label}
                    </button>
                ))}
            </div>

            {loading && (
                <Paragraph property="text-center text-gray-500 py-8">{"Načítání stáží..."}</Paragraph>
            )}

            {!loading && error && (
                <Paragraph property="text-center text-red-500 py-8">{error}</Paragraph>
            )}

            {!loading && !error && (
                <>
                    <Container property={"mb-8 space-y-4"}>
                        {filteredApproved.length === 0 ? (
                            <Paragraph property="text-center text-gray-500 py-8">
                                {"Žádné praxe."}
                            </Paragraph>
                        ) : (
                            filteredApproved.map((entity) => (
                                <PraxeDepartmentEntity
                                    key={entity.student_practice_id || entity.practice_id}
                                    entity={entity}
                                    type="approved"
                                    onView={() => handleView("approved_practices", entity)}
                                    onClick={() => handleClick("approved_practices", entity)}
                                />
                            ))
                        )}
                    </Container>

                    <Container property={"flex items-center justify-between mb-6 mt-4"}>
                        <Headings sizeTag={"h3"} property={"mt-2"}>
                            {"Schvalovací kolečko"}
                        </Headings>
                    </Container>

                    <Container property={"mt-4 mb-8 space-y-4"}>
                        {toApprove.length === 0 ? (
                            <Paragraph property="text-center text-gray-500 py-8">
                                {"Žádné stáže čekající na schválení."}
                            </Paragraph>
                        ) : (
                            toApprove.map((entity) => (
                                <PraxeDepartmentEntity
                                    key={entity.practice_id}
                                    entity={entity}
                                    onView={() => handleView("to_approve_practices", entity)}
                                    onClick={() => handleClick("to_approve_practices", entity)}
                                    type="to_approve"
                                />
                            ))
                        )}
                    </Container>

                    {/* FE-004: schválené nabídky jsou po automatické aktivaci stále
                        viditelné a spravovatelné (SRS analysis.txt:2248) */}
                    <Container property={"flex items-center justify-between mb-6 mt-4"}>
                        <Headings sizeTag={"h3"} property={"mt-2"}>
                            {"Aktivní nabídky"}
                        </Headings>
                    </Container>

                    <Container property={"mt-4 mb-8 space-y-4"}>
                        {activeOffers.length === 0 ? (
                            <Paragraph property="text-center text-gray-500 py-8">
                                {"Žádné aktivní nabídky."}
                            </Paragraph>
                        ) : (
                            activeOffers.map((entity) => (
                                <PraxeDepartmentEntity
                                    key={entity.practice_id}
                                    entity={entity}
                                    onView={() => handleView("active_offers", entity)}
                                    type="active_offers"
                                />
                            ))
                        )}
                    </Container>
                </>
            )}
            {showPop &&
                <PopUpCon
                    onClose={handleClosePop}
                    onSubmit={handleApprove}
                    onSubmitText={"Schválit"}
                    onReject={handleRejectStart}
                    onRejectText={"Zamítnout"}
                    title={"Opravdu chcete změnit stav nabídky?"}
                    text={`Chcete změnit stav nabídky: ${selectedEntity?.title || ""}?`}
                />
            }
            {rejectPop &&
                <PopUpCon
                    onClose={resetRejectDialog}
                    onSubmit={handleReject}
                    onSubmitText={"Zamítnout"}
                    onReject={resetRejectDialog}
                    onRejectText={"Zrušit"}
                    title={"Důvod zamítnutí"}
                    text={"Zadejte důvod zamítnutí nabídky. Důvod uvidí organizace."}
                >
                    <Container property={"mt-4 mb-4 px-4"}>
                        <label className="block text-sm font-medium text-gray-700" htmlFor="reject-reason">
                            {"Důvod zamítnutí"}
                            <textarea
                                id="reject-reason"
                                value={rejectReason}
                                onChange={(event) => {
                                    setRejectReason(event.target.value);
                                    if (rejectError) setRejectError(null);
                                }}
                                aria-describedby={rejectError ? "reject-reason-error" : undefined}
                                className="mt-1 w-full p-3 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500 min-h-[100px] resize-none text-sm"
                            />
                        </label>
                        {rejectError && (
                            <p id="reject-reason-error" role="alert" className="mt-2 text-xs text-red-500">
                                {rejectError}
                            </p>
                        )}
                    </Container>
                </PopUpCon>
            }
        </>
    )
}
