import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import SpravaStaziPage from './SpravaStaziPage';
import { useNabidkaAPI } from '@api/nabidka/nabidkaAPI';
import { useUser } from '@hooks/UserProvider';
import { useMessage } from '@hooks/MessageContext';
import { useApi } from '@hooks/useApi';
import { useSubjectAPI } from '@api/subject/subjectAPI';

jest.mock('@api/nabidka/nabidkaAPI');
jest.mock('@hooks/UserProvider');
jest.mock('@hooks/MessageContext');
jest.mock('@hooks/useApi');
jest.mock('@api/subject/subjectAPI');
jest.mock('@core/Button/BackButton', () => () => null);
jest.mock('@components/Praxe/PraxeDepartmentEntity', () => ({ entity, type, onClick }) => (
    <div data-testid="practice-entity">
        <span>{entity.title || entity.practice_title || entity.student_full_name}</span>
        {type === 'to_approve' && (
            <button type="button" onClick={onClick}>{"Změnit stav nabídky"}</button>
        )}
    </div>
));

// jsdom 16 neumí Blob.text(); produkční prohlížeče ano. Doplnění jen pro testy.
if (typeof Blob !== 'undefined' && typeof Blob.prototype.text !== 'function') {
    Blob.prototype.text = function () {
        return new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result));
            reader.onerror = () => reject(reader.error);
            reader.readAsText(this);
        });
    };
}

// Klíče a hlavičky převzaté z backend/api/export_service.py (EXPORT_COLUMNS).
const EXPORT_COLUMNS = {
    student_practice_id: 'ID přihlášky',
    student: 'Student',
    student_email: 'Email studenta',
    practice_title: 'Praxe',
    organization: 'Organizace',
    subject: 'Obor / Předmět',
    workflow_state: 'Stav',
    application_date: 'Datum přihlášky',
    start_date: 'Termín od',
    end_date: 'Termín do',
    hours_completed: 'Dokončené hodiny',
    garant: 'Garant',
    academic_year: 'Akademický rok',
};
const ALL_COLUMNS = Object.keys(EXPORT_COLUMNS).join(',');

const riskTypes = ['APPROVAL_STALLED', 'ENDED_NO_CREDIT', 'OVERDUE_END', 'MISSING_DOCUMENTS', 'FUTURE_TYPE', undefined];
const items = riskTypes.map((risk_type, index) => ({
    student_practice_id: index + 1,
    student_name: `Student ${index + 1}`,
    practice_title: `Praxe ${index + 1}`,
    employer_name: 'Firma',
    workflow_state: 'STARTED',
    risk_type,
    risk_reason: `Důvod ${index + 1}`,
}));

const stateNames = [
    'APPLIED', 'PRELIMINARY_APPROVED', 'REJECTED', 'CONTRACTED', 'STARTED', 'ENDED', 'COMPLETED',
    'AWAITING_CONTRACT', 'AWAITING_DOCUMENTS', 'DOCUMENTS_REJECTED', 'AWAITING_CONTENT_APPROVAL',
    'CONTENT_REJECTED', 'CONTENT_APPROVED', 'DOCUMENTS_RESUBMITTED',
];
const stateCounts = Object.fromEntries(stateNames.map((name, index) => [name, index]));

async function loadDashboard(total = 60, { approved = [], toApprove = [], activeOffers = [], stats = {} } = {}) {
    const nabidkaAPI = {
        getNabidkyByUserDepartment: jest.fn().mockResolvedValue({
            approved_practices: approved,
            to_approve_practices: toApprove,
            active_offers: activeOffers,
        }),
        getAdminPractices: jest.fn(),
        changeStatus: jest.fn().mockResolvedValue({}),
        transitionPractice: jest.fn().mockResolvedValue({}),
    };
    useNabidkaAPI.mockReturnValue(nabidkaAPI);
    useUser.mockReturnValue({ user: { isAdmin: () => false } });
    const addMessage = jest.fn();
    useMessage.mockReturnValue({ addMessage });
    useSubjectAPI.mockReturnValue({
        getDepartmentSubjects: jest.fn().mockResolvedValue([{ subject_id: 7, subject_name: 'Odborná praxe' }]),
    });
    const api = {
        get: jest.fn().mockResolvedValue({
            data: {
                at_risk_items: items,
                at_risk_count: total,
                state_counts: stateCounts,
                contract_pending_count: 2,
                total_active: 10,
                contract_overdue_days: 7,
                credit_alert_days: 14,
                ...stats,
            },
        }),
    };
    useApi.mockReturnValue(api);
    render(<MemoryRouter><SpravaStaziPage /></MemoryRouter>);
    const panel = await screen.findByRole('region', { name: 'Praxe vyžadující pozornost' });
    return { panel, api, nabidkaAPI, addMessage };
}

test('rozlišuje všechny typy rizika textem a ikonou, neznámé a chybějící typy neutrálně', async () => {
    const { panel } = await loadDashboard();
    const rows = within(panel).getAllByRole('listitem');
    const labels = ['Zdlouhavé schvalování', 'Ukončeno bez zápočtu déle než 14 dní', 'Po termínu ukončení', 'Chybějící dokumenty / smlouva', 'Jiné upozornění', 'Jiné upozornění'];
    labels.forEach((label, index) => {
        expect(within(rows[index]).getByText(label)).toBeInTheDocument();
        expect(within(rows[index]).getByText(`Důvod ${index + 1}`)).toBeInTheDocument();
        expect(within(rows[index]).getByText(index < 4 ? '⚠' : 'ⓘ')).toHaveAttribute('aria-hidden', 'true');
    });
    expect(within(rows[4]).getByText('Jiné upozornění')).toHaveClass('text-gray-800');
    expect(within(rows[5]).getByText('Jiné upozornění')).toHaveClass('text-gray-800');
});

test('uvádí zobrazený a skutečný počet, když je seznam zkrácený', async () => {
    const { panel } = await loadDashboard();
    expect(within(panel).getByText('Zobrazeno 6 z 60')).toBeInTheDocument();
});

test('neuvádí zkrácení při úplném seznamu', async () => {
    const { panel } = await loadDashboard(items.length);
    expect(within(panel).queryByText(/Zobrazeno/)).not.toBeInTheDocument();
});

test('přehled stavů má 14 tlačítek a kliknutí nastaví filtr', async () => {
    await loadDashboard();
    const region = screen.getByRole('region', { name: 'Počty podle stavu' });
    const buttons = within(region).getAllByRole('button');
    expect(buttons).toHaveLength(14);
    expect(within(region).getByRole('button', { name: /Čeká na schválení garanta/ })).toHaveTextContent('0');

    fireEvent.click(within(region).getByRole('button', { name: /Zahájeno/ }));

    expect(within(region).getByRole('button', { name: /Zahájeno/ })).toHaveAttribute('aria-pressed', 'true');
});

test('položka rizika vede na kartu praxe', async () => {
    const { panel } = await loadDashboard();
    expect(within(panel).getAllByRole('link')[0]).toHaveAttribute('href', '/karta-praxe/1');
});

test('záložka Čeká na zasmluvnění filtruje podle AWAITING_CONTRACT', async () => {
    const approved = [
        { student_practice_id: 101, practice_id: 1, workflow_state: 'AWAITING_CONTRACT', student_full_name: 'Čekající' },
        { student_practice_id: 102, practice_id: 2, workflow_state: 'PRELIMINARY_APPROVED', student_full_name: 'Předběžný' },
        { student_practice_id: 103, practice_id: 3, workflow_state: 'CONTRACTED', student_full_name: 'Zasmluvněný' },
    ];
    await loadDashboard(60, { approved });
    expect(screen.getAllByTestId('practice-entity')).toHaveLength(3);

    fireEvent.click(screen.getByRole('button', { name: 'Čeká na zasmluvnění' }));

    const shown = screen.getAllByTestId('practice-entity');
    expect(shown).toHaveLength(1);
    expect(shown[0]).toHaveTextContent('Čekající');
});

test('eskalační panel zobrazí praxe s contract_overdue a práh ze statistik', async () => {
    const approved = [{
        student_practice_id: 201,
        practice_id: 4,
        workflow_state: 'AWAITING_CONTRACT',
        student_full_name: 'Alena',
        practice_title: 'Praxe po termínu',
        contract_overdue: true,
    }];
    await loadDashboard(60, { approved, stats: { contract_overdue_days: 10 } });

    expect(screen.getByText('⏳ Praxe čekající na smlouvu déle než 10 dní:')).toBeInTheDocument();
    expect(screen.getByText('Tato praxe čeká na zasmluvnění déle než 10 dní. Doporučujeme urychleně kontaktovat studenta nebo zaměstnavatele.')).toBeInTheDocument();
    expect(screen.getByText('Smlouva po termínu')).toBeInTheDocument();
});

test('eskalační panel nezobrazí praxi bez contract_overdue', async () => {
    const approved = [{
        student_practice_id: 202,
        practice_id: 5,
        workflow_state: 'AWAITING_CONTRACT',
        student_full_name: 'Bedřich',
        practice_title: 'Praxe v termínu',
        contract_overdue: false,
    }];
    await loadDashboard(60, { approved });

    expect(screen.queryByText(/Praxe čekající na smlouvu/)).not.toBeInTheDocument();
});

describe('DK-09 obnovování dashboardu', () => {
    const statsCalls = (api) => api.get.mock.calls.filter(([url]) => url === '/dashboard/stats/').length;

    test('polling zavolá statistiky znovu, aniž by přepnul načítání', async () => {
        jest.useFakeTimers();
        try {
            const { api } = await loadDashboard();
            expect(statsCalls(api)).toBe(1);

            await act(async () => {
                jest.advanceTimersByTime(30000);
                await Promise.resolve();
                await Promise.resolve();
            });

            expect(statsCalls(api)).toBe(2);
            expect(screen.queryByText('Načítání stáží...')).not.toBeInTheDocument();
        } finally {
            jest.useRealTimers();
        }
    });

    test('návrat na kartu (focus) obnoví data', async () => {
        const { api } = await loadDashboard();
        expect(statsCalls(api)).toBe(1);

        await act(async () => {
            window.dispatchEvent(new Event('focus'));
        });

        await waitFor(() => expect(statsCalls(api)).toBe(2));
    });

    test('úspěšný tichý refresh vyléčí chybu z prvního načtení', async () => {
        const nabidkaAPI = {
            getNabidkyByUserDepartment: jest.fn()
                .mockRejectedValueOnce(new Error('výpadek'))
                .mockResolvedValue({ approved_practices: [{ student_practice_id: 7, student_full_name: 'Obnovený' }], to_approve_practices: [], active_offers: [] }),
            getAdminPractices: jest.fn(),
        };
        useNabidkaAPI.mockReturnValue(nabidkaAPI);
        useUser.mockReturnValue({ user: { isAdmin: () => false } });
        useMessage.mockReturnValue({ addMessage: jest.fn() });
        useSubjectAPI.mockReturnValue({ getDepartmentSubjects: jest.fn().mockResolvedValue([]) });
        useApi.mockReturnValue({ get: jest.fn().mockResolvedValue({ data: { at_risk_items: [], state_counts: {} } }) });
        render(<MemoryRouter><SpravaStaziPage /></MemoryRouter>);

        expect(await screen.findByText('Nepodařilo se načíst stáže. Zkuste to prosím znovu.')).toBeInTheDocument();

        await act(async () => {
            window.dispatchEvent(new Event('focus'));
        });

        await waitFor(() => expect(screen.queryByText('Nepodařilo se načíst stáže. Zkuste to prosím znovu.')).not.toBeInTheDocument());
        expect(await screen.findByText('Obnovený')).toBeInTheDocument();
    });

    test('selhání tichého refreshe nesmaže data ani nezobrazí chybu', async () => {
        const { nabidkaAPI, api } = await loadDashboard(60, { approved: [{ student_practice_id: 8, student_full_name: 'Zůstává' }] });
        expect(screen.getByText('Zůstává')).toBeInTheDocument();
        nabidkaAPI.getNabidkyByUserDepartment.mockRejectedValueOnce(new Error('výpadek'));
        api.get.mockRejectedValueOnce(new Error('výpadek'));

        await act(async () => {
            window.dispatchEvent(new Event('focus'));
        });

        await waitFor(() => expect(nabidkaAPI.getNabidkyByUserDepartment).toHaveBeenCalledTimes(2));
        expect(screen.getByText('Zůstává')).toBeInTheDocument();
        expect(screen.queryByText('Nepodařilo se načíst stáže. Zkuste to prosím znovu.')).not.toBeInTheDocument();
    });
});

describe('schvalovací dialog', () => {
    async function openDialog() {
        const handles = await loadDashboard(60, { toApprove: [{ practice_id: 9, title: 'AT Inzerát' }] });
        fireEvent.click(await screen.findByRole('button', { name: 'Změnit stav nabídky' }));
        return handles;
    }

    test('schválení pošle changeStatus a zobrazí toast', async () => {
        const { nabidkaAPI, addMessage } = await openDialog();

        fireEvent.click(screen.getByRole('button', { name: 'Schválit' }));

        await waitFor(() => expect(nabidkaAPI.changeStatus).toHaveBeenCalledWith(9, { approval_status: 1 }));
        expect(addMessage).toHaveBeenCalledWith('Nabídka byla schválena', 'S');
    });

    test('zamítnutí bez důvodu zobrazí chybu a nic neodešle', async () => {
        const { nabidkaAPI } = await openDialog();

        fireEvent.click(screen.getByRole('button', { name: 'Zamítnout' }));
        expect(screen.getByLabelText('Důvod zamítnutí')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Zamítnout' }));

        expect(await screen.findByText('Důvod zamítnutí je povinný.')).toBeInTheDocument();
        expect(nabidkaAPI.transitionPractice).not.toHaveBeenCalled();
        expect(nabidkaAPI.changeStatus).not.toHaveBeenCalled();
    });

    test('zamítnutí s důvodem volá transitionPractice a zobrazí toast', async () => {
        const { nabidkaAPI, addMessage } = await openDialog();

        fireEvent.click(screen.getByRole('button', { name: 'Zamítnout' }));
        fireEvent.change(screen.getByLabelText('Důvod zamítnutí'), { target: { value: '  Nesplňuje požadavky  ' } });
        fireEvent.click(screen.getByRole('button', { name: 'Zamítnout' }));

        await waitFor(() => expect(nabidkaAPI.transitionPractice).toHaveBeenCalledWith(9, 2, 'Nesplňuje požadavky'));
        expect(addMessage).toHaveBeenCalledWith('Nabídka byla zamítnuta', 'S');
        expect(nabidkaAPI.changeStatus).not.toHaveBeenCalled();
    });
});

describe('filtry exportu', () => {
    let createObjectURL;
    let revokeObjectURL;

    beforeEach(() => {
        createObjectURL = window.URL.createObjectURL;
        revokeObjectURL = window.URL.revokeObjectURL;
        window.URL.createObjectURL = jest.fn().mockReturnValue('blob:export');
        window.URL.revokeObjectURL = jest.fn();
        jest.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    });

    afterEach(() => {
        window.URL.createObjectURL = createObjectURL;
        window.URL.revokeObjectURL = revokeObjectURL;
        jest.restoreAllMocks();
    });

    const filters = () => within(screen.getByRole('group', { name: 'Filtry exportu' }));
    const columns = () => within(screen.getByRole('group', { name: 'Sloupce exportu' }));

    function exportResponse(api, status = 200, payload = null) {
        const data = payload === null ? new Blob(['data']) : new Blob([JSON.stringify(payload)]);
        api.get.mockResolvedValue({ status, data, headers: {} });
        return api.get;
    }

    test('texty podle BDD: Akademický rok, formát XLSX/CSV a jedno tlačítko Exportovat', async () => {
        await loadDashboard();

        expect(filters().getByLabelText('Akademický rok')).toBeInTheDocument();
        expect(screen.getByLabelText('Formát')).toBeInTheDocument();
        expect(screen.getByRole('option', { name: 'XLSX' })).toBeInTheDocument();
        expect(screen.getByRole('option', { name: 'CSV' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Exportovat' })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Export XLSX' })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Export CSV' })).not.toBeInTheDocument();
    });

    test('nabízí sloupce s hlavičkami backendu a Termín jako jeden výběr', async () => {
        await loadDashboard();

        const checkboxes = columns().getAllByRole('checkbox');
        expect(checkboxes).toHaveLength(12);
        checkboxes.forEach((checkbox) => expect(checkbox).toBeChecked());
        ['Student', 'Organizace', 'Termín', 'Stav', 'Garant'].forEach((label) => {
            expect(columns().getByRole('checkbox', { name: label })).toBeInTheDocument();
        });
        expect(columns().queryByRole('checkbox', { name: 'Termín od' })).not.toBeInTheDocument();
        expect(columns().queryByRole('checkbox', { name: 'Termín do' })).not.toBeInTheDocument();
    });

    test.each([
        ['XLSX', 'xlsx'],
        ['CSV', 'csv'],
    ])('export %s odešle zvolený formát se všemi sloupci a stáhne soubor', async (label, format) => {
        const { api } = await loadDashboard();
        const get = exportResponse(api);

        fireEvent.change(screen.getByLabelText('Formát'), { target: { value: format } });
        fireEvent.click(screen.getByRole('button', { name: 'Exportovat' }));

        await waitFor(() => expect(get).toHaveBeenCalledWith('/export-data/', {
            params: { format, columns: ALL_COLUMNS },
            responseType: 'blob',
        }));
        await waitFor(() => expect(window.URL.revokeObjectURL).toHaveBeenCalledWith('blob:export'));
        expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledTimes(1);
    });

    test.each([200, 202])('posílá všechny vyplněné filtry přes params i pro HTTP %s', async (status) => {
        const { api, addMessage } = await loadDashboard();
        await screen.findByRole('option', { name: 'Odborná praxe' });
        const get = exportResponse(api, status);

        fireEvent.change(filters().getByLabelText('Akademický rok'), { target: { value: '2025' } });
        fireEvent.change(filters().getByLabelText('Stav praxe'), { target: { value: '4' } });
        fireEvent.change(filters().getByLabelText('Předmět'), { target: { value: '7' } });
        fireEvent.change(filters().getByLabelText('Instituce'), { target: { value: '  Firma & syn  ' } });
        fireEvent.change(screen.getByLabelText('Formát'), { target: { value: 'csv' } });
        fireEvent.click(screen.getByRole('button', { name: 'Exportovat' }));

        await waitFor(() => expect(get).toHaveBeenCalledWith('/export-data/', {
            params: {
                format: 'csv',
                columns: ALL_COLUMNS,
                academic_year: '2025',
                workflow_state: '4',
                subject_id: '7',
                institution: 'Firma & syn',
            },
            responseType: 'blob',
        }));
        const expectedMessage = status === 202 ? 'Export se zpracovává. Budete notifikováni po dokončení.' : 'Export CSV byl úspěšně vygenerován.';
        await waitFor(() => expect(addMessage).toHaveBeenCalledWith(expectedMessage, status === 202 ? 'I' : 'S'));
        expect(window.URL.createObjectURL).toHaveBeenCalledTimes(status === 202 ? 0 : 1);
    });

    test('202 zobrazí zprávu z pole message', async () => {
        const { api, addMessage } = await loadDashboard();
        exportResponse(api, 202, { export_id: 'abc', status: 'processing', message: 'Export běží na pozadí.' });

        fireEvent.click(screen.getByRole('button', { name: 'Exportovat' }));

        await waitFor(() => expect(addMessage).toHaveBeenCalledWith('Export běží na pozadí.', 'I'));
        expect(window.URL.createObjectURL).not.toHaveBeenCalled();
    });

    test('odškrtnutí Termín odebere start_date i end_date z columns', async () => {
        const { api } = await loadDashboard();
        fireEvent.click(columns().getByRole('checkbox', { name: 'Termín' }));
        fireEvent.click(columns().getByRole('checkbox', { name: 'Student' }));
        const get = exportResponse(api);

        fireEvent.click(screen.getByRole('button', { name: 'Exportovat' }));

        const expected = ALL_COLUMNS.split(',')
            .filter((key) => !['student', 'start_date', 'end_date'].includes(key))
            .join(',');
        await waitFor(() => expect(get).toHaveBeenCalledWith('/export-data/', {
            params: { format: 'xlsx', columns: expected },
            responseType: 'blob',
        }));
    });

    test('bez vybraného sloupce export neodešle a zobrazí hlášku', async () => {
        const { api } = await loadDashboard();
        columns().getAllByRole('checkbox').forEach((checkbox) => fireEvent.click(checkbox));

        fireEvent.click(screen.getByRole('button', { name: 'Exportovat' }));

        expect(await screen.findByText('Vyberte alespoň jeden sloupec.')).toBeInTheDocument();
        expect(api.get.mock.calls.some(([url]) => url === '/export-data/')).toBe(false);
    });

    test('vymazané hodnoty a samotné mezery neposílá', async () => {
        const { api } = await loadDashboard();
        for (const label of ['Akademický rok', 'Stav praxe', 'Předmět']) {
            fireEvent.change(filters().getByLabelText(label), { target: { value: '6' } });
            fireEvent.change(filters().getByLabelText(label), { target: { value: '' } });
        }
        fireEvent.change(filters().getByLabelText('Instituce'), { target: { value: '   ' } });
        const get = exportResponse(api);

        fireEvent.click(screen.getByRole('button', { name: 'Exportovat' }));

        await waitFor(() => expect(get).toHaveBeenCalledWith('/export-data/', {
            params: { format: 'xlsx', columns: ALL_COLUMNS },
            responseType: 'blob',
        }));
    });

    test('chybu exportu z Blob zobrazí textem ze serveru', async () => {
        const { api, addMessage } = await loadDashboard();
        api.get.mockRejectedValue({
            response: { data: new Blob([JSON.stringify({ detail: 'Pro váš účet neexistuje žádný exportní rozsah.' })]) },
        });

        fireEvent.click(screen.getByRole('button', { name: 'Exportovat' }));

        await waitFor(() => expect(addMessage).toHaveBeenCalledWith('Pro váš účet neexistuje žádný exportní rozsah.', 'E'));
    });

    test('bez čitelné chyby zobrazí fallback', async () => {
        const { api, addMessage } = await loadDashboard();
        api.get.mockRejectedValue({ response: { data: new Blob(['<html>Chyba</html>']) } });

        fireEvent.click(screen.getByRole('button', { name: 'Exportovat' }));

        await waitFor(() => expect(addMessage).toHaveBeenCalledWith('Něco se pokazilo', 'E'));
    });
});
