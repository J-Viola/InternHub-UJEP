import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import EvaluationForm from './EvaluationForm';
import { useStudentPracticeAPI } from '@api/student_practice/student_practiceAPI';
import { useApi } from '@hooks/useApi';
import { useUser } from '@hooks/UserProvider';
import { useMessage } from '@hooks/MessageContext';
import User from '@auth/UserObj';

jest.mock('@api/student_practice/student_practiceAPI');
jest.mock('@hooks/useApi');
jest.mock('@hooks/UserProvider');
jest.mock('@hooks/MessageContext');


jest.mock('@core/Button/BackButton', () => () => <button>Back</button>);

const makeUser = (role) => {
    const user = new User();
    user.setUser({ role, user_id: 2, username: `u_${role}`, email: `${role}@test.cz` });
    return user;
};

const endedEntity = {
    student_practice_id: 9,
    student_practice_status: { workflow_status: 'ENDED' },
};

const LocationDisplay = () => {
    const location = useLocation();
    return <div data-testid="location">{location.pathname}</div>;
};

describe('EvaluationForm — FE-014 role guard a navigace po uložení', () => {
    const mockGetCard = jest.fn();
    const mockPost = jest.fn();
    const mockAddMessage = jest.fn();

    const renderForm = () =>
        render(
            <MemoryRouter initialEntries={['/evaluace/9']}>
                <LocationDisplay />
                <Routes>
                    <Route path="/evaluace/:id" element={<EvaluationForm />} />
                </Routes>
            </MemoryRouter>
        );

    beforeEach(() => {
        useStudentPracticeAPI.mockReturnValue({ getStudentPracticeCard: mockGetCard });
        useApi.mockReturnValue({ post: mockPost });
        useMessage.mockReturnValue({ addMessage: mockAddMessage });
        mockGetCard.mockResolvedValue(endedEntity);
    });

    afterEach(() => {
        jest.clearAllMocks();
    });

    test('student nemůže odevzdat evaluaci (role guard)', async () => {
        useUser.mockReturnValue({ user: makeUser('ST') });
        renderForm();

        await waitFor(() => {
            expect(screen.getByText("Evaluace je dostupná pouze mentorovi.")).toBeInTheDocument();
        });
        expect(screen.queryByRole('button', { name: "Odeslat evaluaci" })).not.toBeInTheDocument();
    });

    test('po úspěšném uložení naviguje na kartu praxes (ne na neexistující /praxe/:id)', async () => {
        useUser.mockReturnValue({ user: makeUser('VY') });
        mockPost.mockResolvedValue({ data: { evaluation_id: 1 } });

        renderForm();

        await waitFor(() => {
            expect(screen.getByRole('button', { name: "Odeslat evaluaci" })).toBeInTheDocument();
        });

        // PDF protokol je povinný
        const file = new File(['%PDF-1.4 test'], 'protokol.pdf', { type: 'application/pdf' });
        const fileInput = screen.getByLabelText("Podepsaný hodnotící arch (PDF)");
        fireEvent.change(fileInput, { target: { files: [file] } });

        fireEvent.click(screen.getByRole('button', { name: "Odeslat evaluaci" }));

        await waitFor(() => {
            expect(mockPost).toHaveBeenCalledTimes(1);
        });
        expect(mockAddMessage).toHaveBeenCalledWith("Evaluace byla úspěšně odeslána", 'S');
        // FE-014: dříve `/praxe/:id` (neexistující route → 404 stránka)
        await waitFor(() => {
            expect(screen.getByTestId('location')).toHaveTextContent('/karta-praxe/9');
        });
        expect(mockPost).toHaveBeenCalledTimes(1);
    });

    test('nahrání PDF neposílá ruční Content-Type (boundary nastaví prohlížeč)', async () => {
        useUser.mockReturnValue({ user: makeUser('VY') });
        mockPost.mockResolvedValue({ data: { evaluation_id: 1 } });

        renderForm();

        const file = new File(['%PDF-1.4 test'], 'protokol.pdf', { type: 'application/pdf' });
        const fileInput = await screen.findByLabelText("Podepsaný hodnotící arch (PDF)");
        fireEvent.change(fileInput, { target: { files: [file] } });
        fireEvent.click(screen.getByRole('button', { name: "Odeslat evaluaci" }));

        await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
        const [url, body, config] = mockPost.mock.calls[0];
        expect(url).toBe('/student-practices/evaluations/');
        expect(body).toBeInstanceOf(FormData);
        // axios 1.x s JSON hlavičkou převádí FormData na JSON; ruční
        // "multipart/form-data" zase ztratí boundary → server vrací PARSE_ERROR.
        expect(config).toBeUndefined();
    });

    // --- WP-7 / B-10 (UC12): texty formuláře dle BDD ---
    test('B-10: nadpis je „Evaluace studenta“ a tlačítko „Odeslat evaluaci“', async () => {
        useUser.mockReturnValue({ user: makeUser('VY') });
        renderForm();

        expect(await screen.findByText("Evaluace studenta")).toBeInTheDocument();
        expect(screen.queryByText("Hodnocení praxe")).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: "Odeslat evaluaci" })).toBeInTheDocument();
    });

    test('UC12 AC-06: bez nahraného archu se zobrazí povinná hláška', async () => {
        useUser.mockReturnValue({ user: makeUser('VY') });
        renderForm();

        fireEvent.click(await screen.findByRole('button', { name: "Odeslat evaluaci" }));

        expect(await screen.findByText("Nahrání podepsaného hodnotícího archu je povinné")).toBeInTheDocument();
        expect(mockPost).not.toHaveBeenCalled();
    });

    test('UC12 AC-04: ne-PDF soubor je odmítnut hláškou', async () => {
        useUser.mockReturnValue({ user: makeUser('VY') });
        renderForm();

        const docx = new File(['test'], 'hodnoceni.docx', { type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' });
        const fileInput = await screen.findByLabelText("Podepsaný hodnotící arch (PDF)");
        fireEvent.change(fileInput, { target: { files: [docx] } });

        expect(await screen.findByText("Povolený formát je pouze PDF")).toBeInTheDocument();
    });

    test('UC12 AC-01: před ukončením praxe se zobrazí hláška o nedostupnosti', async () => {
        useUser.mockReturnValue({ user: makeUser('VY') });
        mockGetCard.mockResolvedValue({
            student_practice_id: 9,
            student_practice_status: { workflow_status: 'CONTRACTED' },
        });
        renderForm();

        expect(await screen.findByText("Evaluace je dostupná až po ukončení praxe")).toBeInTheDocument();
        expect(screen.getByRole('button', { name: "Odeslat evaluaci" })).toBeDisabled();
    });
});
