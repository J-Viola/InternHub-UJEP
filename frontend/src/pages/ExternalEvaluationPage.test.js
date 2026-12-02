import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import ExternalEvaluationPage from './ExternalEvaluationPage';
import { useApi } from '@hooks/useApi';

jest.mock('@hooks/useApi');

const TOKEN = 'token-abc';
const EVALUATION_URL = `/student-practices/external-evaluation/${TOKEN}/`;

const entity = {
    practice_title: 'Praxe u firmy ABC',
    student_name: 'Jan Student',
    employer_name: 'Firma ABC s.r.o.',
    contact_name: 'Petr Mentor',
    start_date: '01.02.2026',
    end_date: '31.05.2026',
};

const mockGet = jest.fn();
const mockPost = jest.fn();

const renderPage = (token = TOKEN) =>
    render(
        <MemoryRouter initialEntries={[`/evaluace-externi/${token}`]}>
            <Routes>
                <Route path="/evaluace-externi/:token" element={<ExternalEvaluationPage />} />
            </Routes>
        </MemoryRouter>
    );

const attachPdf = async (name = 'hodnotici-arch.pdf', type = 'application/pdf') => {
    const file = new File(['%PDF-1.4 test'], name, { type });
    const input = await screen.findByLabelText('Podepsaný hodnotící arch (PDF)');
    fireEvent.change(input, { target: { files: [file] } });
    return file;
};

describe('ExternalEvaluationPage — veřejné hodnocení externím mentorem (R-10)', () => {
    beforeEach(() => {
        useApi.mockReturnValue({ get: mockGet, post: mockPost });
        mockGet.mockResolvedValue({ data: entity });
    });

    afterEach(() => {
        jest.clearAllMocks();
    });

    test('načte data bez přihlášení a zobrazí údaje o praxi', async () => {
        renderPage();

        expect(await screen.findByText('Praxe u firmy ABC')).toBeInTheDocument();
        expect(mockGet).toHaveBeenCalledWith(EVALUATION_URL);
        // Bez auth: žádná druhá konfigurace požadavku (hlavičky/token).
        expect(mockGet.mock.calls[0]).toHaveLength(1);

        expect(screen.getByText('Jan Student')).toBeInTheDocument();
        expect(screen.getByText('Firma ABC s.r.o.')).toBeInTheDocument();
        expect(screen.getByText('Petr Mentor')).toBeInTheDocument();
        expect(screen.getByText(/01\.02\.2026/)).toBeInTheDocument();
        expect(screen.getByText(/31\.05\.2026/)).toBeInTheDocument();
    });

    test('vykreslí stejná pole jako EvaluationForm', async () => {
        renderPage();

        expect(await screen.findByLabelText('Odbornost')).toBeInTheDocument();
        expect(screen.getByLabelText('Komunikace')).toBeInTheDocument();
        expect(screen.getByLabelText('Iniciativa')).toBeInTheDocument();
        expect(screen.getByLabelText('Odbornost – komentář')).toBeInTheDocument();
        expect(screen.getByLabelText('Komunikace – komentář')).toBeInTheDocument();
        expect(screen.getByLabelText('Iniciativa – komentář')).toBeInTheDocument();
        expect(screen.getByLabelText('Celkové hodnocení')).toBeInTheDocument();
        expect(screen.getByLabelText('Podepsaný hodnotící arch (PDF)')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Odeslat evaluaci' })).toBeInTheDocument();
    });

    test('bez nahraného PDF se zobrazí povinná hláška a nic se neodešle', async () => {
        renderPage();

        fireEvent.click(await screen.findByRole('button', { name: 'Odeslat evaluaci' }));

        expect(
            await screen.findByText('Nahrání podepsaného hodnotícího archu je povinné')
        ).toBeInTheDocument();
        expect(mockPost).not.toHaveBeenCalled();
    });

    test('ne-PDF soubor je odmítnut', async () => {
        renderPage();

        const docx = new File(['test'], 'hodnoceni.docx', {
            type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        });
        fireEvent.change(await screen.findByLabelText('Podepsaný hodnotící arch (PDF)'), {
            target: { files: [docx] },
        });

        expect(await screen.findByText('Povolený formát je pouze PDF')).toBeInTheDocument();
        expect(mockPost).not.toHaveBeenCalled();
    });

    test('úspěšné odeslání pošle FormData bez ručního Content-Type a zobrazí potvrzení', async () => {
        mockPost.mockResolvedValue({ data: { evaluation_id: 1 } });

        renderPage();
        const file = await attachPdf();
        expect(screen.getByText(new RegExp(`Vybrán soubor.*${file.name}`))).toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', { name: 'Odeslat evaluaci' }));

        await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
        const [url, body, config] = mockPost.mock.calls[0];
        expect(url).toBe(EVALUATION_URL);
        expect(body).toBeInstanceOf(FormData);
        expect(body.get('pdf_file')).toBeInstanceOf(File);
        expect(body.get('expertise_rating')).toBe('5');
        expect(body.get('communication_rating')).toBe('5');
        expect(body.get('initiative_rating')).toBe('5');
        // Content-Type s boundary nastaví prohlížeč sám; ruční hlavička by boundary ztratila.
        expect(config).toBeUndefined();

        expect(await screen.findByText('Hodnocení bylo odesláno. Děkujeme.')).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Odeslat evaluaci' })).not.toBeInTheDocument();
    });

    test('neplatný nebo expirovaný odkaz zobrazí českou hlášku a žádný formulář', async () => {
        mockGet.mockRejectedValue({ status: 400, responseData: { detail: 'Odkaz je neplatný nebo vypršel.' } });

        renderPage();

        expect(await screen.findByText('Odkaz je neplatný nebo vypršel.')).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Odeslat evaluaci' })).not.toBeInTheDocument();
    });

    test('bez detailu v odpovědi zobrazí fallback o neplatném odkazu', async () => {
        mockGet.mockRejectedValue({ status: 400 });

        renderPage();

        expect(await screen.findByText('Odkaz je neplatný nebo vypršel.')).toBeInTheDocument();
    });

    test('404 (neexistující odkaz) zobrazí hlášku o neplatném odkazu', async () => {
        mockGet.mockRejectedValue({ status: 404 });

        renderPage();

        expect(await screen.findByText('Odkaz je neplatný nebo vypršel.')).toBeInTheDocument();
    });

    test('409 (už odeslané) zobrazí text z API', async () => {
        mockGet.mockRejectedValue({
            status: 409,
            responseData: { detail: 'Hodnocení už bylo odesláno.' },
        });

        renderPage();

        expect(await screen.findByText('Hodnocení už bylo odesláno.')).toBeInTheDocument();
    });

    test.each([0, 500])('výpadek serveru (status %s) zobrazí fallback o načtení', async (status) => {
        mockGet.mockRejectedValue({ status });

        renderPage();

        expect(
            await screen.findByText('Hodnocení se nepodařilo načíst. Zkuste to prosím znovu.')
        ).toBeInTheDocument();
        expect(screen.queryByText('Odkaz je neplatný nebo vypršel.')).not.toBeInTheDocument();
    });

    test('oba termíny null zobrazí jediné „—“', async () => {
        mockGet.mockResolvedValue({
            data: { ...entity, start_date: null, end_date: null },
        });

        renderPage();

        await screen.findByText('Praxe u firmy ABC');
        expect(screen.getAllByText('—')).toHaveLength(1);
    });

    test('routa /evaluace-externi/:token není obalená ProtectedRoute', () => {
        // Zdroj rout je v index.js; kontrola textu nevyžaduje export routes.
        const fs = require('fs');
        const path = require('path');
        const source = fs.readFileSync(path.join(__dirname, '..', 'index.js'), 'utf8');
        const routeLine = source
            .split('\n')
            .find((line) => line.includes('path="/evaluace-externi/:token"'));

        expect(routeLine).toBeTruthy();
        expect(routeLine).toContain('ExternalEvaluationPageW');
        expect(routeLine).not.toContain('ProtectedRoute');
    });

    test('už použité hodnocení zobrazí text z API', async () => {
        mockGet.mockRejectedValue({
            status: 400,
            responseData: { detail: 'Hodnocení už bylo odesláno.' },
        });

        renderPage();

        expect(await screen.findByText('Hodnocení už bylo odesláno.')).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Odeslat evaluaci' })).not.toBeInTheDocument();
    });

    test('chyba při odeslání zobrazí text z API a formulář zůstane', async () => {
        mockPost.mockRejectedValue({
            status: 400,
            responseData: { detail: 'Hodnocení už bylo odesláno.' },
        });

        renderPage();
        await attachPdf();
        fireEvent.click(screen.getByRole('button', { name: 'Odeslat evaluaci' }));

        expect(await screen.findByText('Hodnocení už bylo odesláno.')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Odeslat evaluaci' })).toBeInTheDocument();
    });

    test('obecná chyba při odeslání zobrazí rozumný fallback', async () => {
        mockPost.mockRejectedValue({ status: 500 });

        renderPage();
        await attachPdf();
        fireEvent.click(screen.getByRole('button', { name: 'Odeslat evaluaci' }));

        expect(
            await screen.findByText('Hodnocení se nepodařilo odeslat. Zkuste to prosím znovu.')
        ).toBeInTheDocument();
    });
});
