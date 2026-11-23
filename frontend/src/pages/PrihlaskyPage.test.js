import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import PrihlaskyPage from './PrihlaskyPage';
import { useStudentPracticeAPI } from '@api/student_practice/student_practiceAPI';
import { useUser } from '@hooks/UserProvider';
import { useMessage } from '@hooks/MessageContext';
import User from '@auth/UserObj';

// Mock the hooks (API helper funkce stavů zůstávají reálné)
jest.mock('@api/student_practice/student_practiceAPI', () => ({
    ...jest.requireActual('@api/student_practice/student_practiceAPI'),
    useStudentPracticeAPI: jest.fn(),
}));
jest.mock('@hooks/UserProvider');
jest.mock('@hooks/MessageContext');

// Mock child components (entity se testuje reálně – nese odkaz na kartu praxe)
jest.mock('@components/Filter/SearchBar', () => ({ value, onChange }) => (
    <input data-testid="search-bar" value={value} onChange={onChange} />
));
jest.mock('@components/core/Form/DropDown', () => () => <div data-testid="drop-down">DropDown</div>);
jest.mock('@core/Button/BackButton', () => () => <button>Back</button>);
jest.mock('@core/Container/PopUpCon', () => ({ onSubmit, onReject, onSubmitText, onRejectText, title, children }) => (
    <div data-testid="popup">
        {title}
        {children}
        <button onClick={onSubmit}>{onSubmitText}</button>
        <button onClick={onReject}>{onRejectText}</button>
    </div>
));

const renderPage = () => render(
    <MemoryRouter>
        <PrihlaskyPage />
    </MemoryRouter>
);

describe('PrihlaskyPage', () => {
    const mockGetProfessorApps = jest.fn();
    const mockGetOrganizationApps = jest.fn();
    const mockUpdateStatus = jest.fn();
    const mockAddMessage = jest.fn();

    // Create a real User instance for professor
    const professorUser = new User();
    professorUser.setUser({
        role: 'VY',
        user_id: 1,
        username: 'profesor',
        email: 'prof@ujep.cz'
    });

    const organizationUser = new User();
    organizationUser.setUser({
        role: 'OWNER',
        user_id: 3,
        username: 'organizace',
        email: 'org@firma.cz'
    });

    beforeEach(() => {
        useStudentPracticeAPI.mockReturnValue({
            getProfessorApplications: mockGetProfessorApps,
            getOrganizationApplications: mockGetOrganizationApps,
            updateStudentPracticeStatus: mockUpdateStatus,
            getAdminPendingApplications: jest.fn(),
        });
        useUser.mockReturnValue({ user: professorUser });
        useMessage.mockReturnValue({ addMessage: mockAddMessage });
    });

    afterEach(() => {
        jest.clearAllMocks();
    });

    test('renders professor applications grouped by employer', async () => {
        const mockData = [
            { student_practice_id: 1, student_full_name: 'Jan Novak', practice_title: 'Praxe 1', employer_name: 'Firma A', can_approve: true, workflow_status: 'APPLIED' },
            { student_practice_id: 2, student_full_name: 'Petr Svoboda', practice_title: 'Praxe 2', employer_name: 'Firma A', can_approve: false },
            { student_practice_id: 3, student_full_name: 'Eva Bila', practice_title: 'Praxe 3', employer_name: 'Firma B', can_approve: true, workflow_status: 'APPLIED' }
        ];
        mockGetProfessorApps.mockResolvedValue(mockData);

        renderPage();

        await waitFor(() => {
            expect(screen.getByText('Firma A')).toBeInTheDocument();
        });
        await waitFor(() => {
            expect(screen.getByText('Firma B')).toBeInTheDocument();
        });

        expect(screen.getByText('Jan Novak')).toBeInTheDocument();
        expect(screen.getByText('Petr Svoboda')).toBeInTheDocument();
        expect(screen.getByText('Eva Bila')).toBeInTheDocument();

        // "Schválit" jen pro záznamy s can_approve (Jan a Eva)
        expect(screen.getAllByRole('button', { name: 'Schválit' })).toHaveLength(2);
    });

    test('shows search and filter for professor', async () => {
        mockGetProfessorApps.mockResolvedValue([]);

        renderPage();

        expect(screen.getByTestId('search-bar')).toBeInTheDocument();
        expect(screen.getByTestId('drop-down')).toBeInTheDocument();
    });

    test('odkaz Karta praxe je v řádku pro garanta/učitele', async () => {
        mockGetProfessorApps.mockResolvedValue([
            { student_practice_id: 11, student_full_name: 'Jan Novak', practice_title: 'Praxe 1', employer_name: 'Firma A', can_approve: true, workflow_status: 'APPLIED' }
        ]);

        renderPage();

        const link = await screen.findByRole('link', { name: 'Karta praxe' });
        expect(link).toHaveAttribute('href', '/karta-praxe/11');
    });

    test('odkaz Karta praxe je v řádku pro organizačního uživatele', async () => {
        useUser.mockReturnValue({ user: organizationUser });
        mockGetOrganizationApps.mockResolvedValue([
            { student_practice_id: 12, student_full_name: 'Eva Bila', practice_title: 'Praxe 2', employer_name: 'Firma B', can_approve: true, workflow_status: 'PRELIMINARY_APPROVED' }
        ]);

        renderPage();

        const link = await screen.findByRole('link', { name: 'Karta praxe' });
        expect(link).toHaveAttribute('href', '/karta-praxe/12');
    });

    test('tlačítka Schválit/Zamítnout se řídí stavem přihlášky', async () => {
        mockGetProfessorApps.mockResolvedValue([
            { student_practice_id: 1, student_full_name: 'Jan Novak', practice_title: 'Praxe 1', employer_name: 'Firma A', can_approve: true, workflow_status: 'APPLIED' },
            { student_practice_id: 2, student_full_name: 'Petr Svoboda', practice_title: 'Praxe 2', employer_name: 'Firma A', can_approve: true, workflow_status: 'CONTRACTED' }
        ]);

        renderPage();

        await screen.findByText('Petr Svoboda');
        expect(screen.getAllByRole('button', { name: 'Schválit' })).toHaveLength(1);
        expect(screen.getAllByRole('button', { name: 'Zamítnout' })).toHaveLength(1);
    });

    test('Schválit provede schválení hned (bez dialogu)', async () => {
        mockGetProfessorApps.mockResolvedValue([
            { student_practice_id: 1, student_full_name: 'Jan Novak', practice_title: 'Praxe 1', employer_name: 'Firma A', can_approve: true, workflow_status: 'APPLIED' }
        ]);
        mockUpdateStatus.mockResolvedValue({ workflow_status: 'PRELIMINARY_APPROVED' });

        renderPage();

        fireEvent.click(await screen.findByRole('button', { name: 'Schválit' }));

        await waitFor(() => {
            expect(mockUpdateStatus).toHaveBeenCalledWith(1, 'approve', {
                workflowStatus: 'APPLIED',
            });
        });
        expect(screen.queryByTestId('popup')).not.toBeInTheDocument();
        await waitFor(() => {
            expect(mockGetProfessorApps).toHaveBeenCalledTimes(2); // Initial + Refresh
        });
    });

    test.each([
        ['AWAITING_CONTRACT', 'Přihláška byla plně schválena'],
        ['CONTRACTED', 'Přihláška byla plně schválena'],
        ['PRELIMINARY_APPROVED', 'Přihláška byla schválena, čeká na schválení organizací'],
        ['CONTENT_APPROVED', 'Obsah praxe byl schválen'],
    ])('po schválení (výsledek %s) hlásí "%s"', async (resultStatus, expectedMessage) => {
        mockGetProfessorApps.mockResolvedValue([
            { student_practice_id: 1, student_full_name: 'Jan Novak', practice_title: 'Praxe 1', employer_name: 'Firma A', can_approve: true, workflow_status: 'APPLIED' }
        ]);
        mockUpdateStatus.mockResolvedValue({ workflow_status: resultStatus });

        renderPage();

        fireEvent.click(await screen.findByRole('button', { name: 'Schválit' }));

        await waitFor(() => {
            expect(mockAddMessage).toHaveBeenCalledWith(expectedMessage, 'S');
        });
    });

    test.each([
        ['REJECTED', 'Přihláška byla zamítnuta'],
        ['CONTENT_REJECTED', 'Obsah praxe byl zamítnut'],
    ])('po zamítnutí (výsledek %s) hlásí "%s"', async (resultStatus, expectedMessage) => {
        mockGetProfessorApps.mockResolvedValue([
            { student_practice_id: 2, student_full_name: 'Petr Svoboda', practice_title: 'Praxe 2', employer_name: 'Firma A', can_approve: true, workflow_status: 'APPLIED' }
        ]);
        mockUpdateStatus.mockResolvedValue({ workflow_status: resultStatus });

        renderPage();

        fireEvent.click(await screen.findByRole('button', { name: 'Zamítnout' }));
        const textarea = screen.getByPlaceholderText("Minimálně 10 znaků...");
        fireEvent.change(textarea, { target: { value: 'Student nevyhovuje podmínkám' } });
        fireEvent.click(screen.getByRole('button', { name: 'Potvrdit' }));

        await waitFor(() => {
            expect(mockAddMessage).toHaveBeenCalledWith(expectedMessage, 'S');
        });
    });

    test('zamítnutí bez důvodu zobrazí chybu a nic neodešle', async () => {
        mockGetProfessorApps.mockResolvedValue([
            { student_practice_id: 2, student_full_name: 'Petr Svoboda', practice_title: 'Praxe 2', employer_name: 'Firma A', can_approve: true, workflow_status: 'APPLIED' }
        ]);

        renderPage();

        fireEvent.click(await screen.findByRole('button', { name: 'Zamítnout' }));
        expect(screen.getByText('Zamítnout přihlášku')).toBeInTheDocument();
        expect(screen.getByLabelText('Důvod zamítnutí')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Potvrdit' })).toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', { name: 'Potvrdit' }));

        expect(mockUpdateStatus).not.toHaveBeenCalled();
        expect(screen.getByTestId('popup')).toBeInTheDocument();
        expect(screen.getAllByText('Důvod zamítnutí je povinný').length).toBeGreaterThan(0);
        expect(mockAddMessage).toHaveBeenCalledWith('Důvod zamítnutí je povinný', 'E');
    });

    test('reject vyžaduje důvod a posílá ho s workflowStatus (FE-002)', async () => {
        mockGetProfessorApps.mockResolvedValue([
            {
                student_practice_id: 2,
                student_full_name: 'Petr Svoboda',
                practice_title: 'Praxe 2',
                employer_name: 'Firma A',
                can_approve: true,
                workflow_status: 'APPLIED',
            }
        ]);
        mockUpdateStatus.mockResolvedValue({ workflow_status: 'REJECTED' });

        renderPage();

        fireEvent.click(await screen.findByRole('button', { name: 'Zamítnout' }));

        const textarea = screen.getByPlaceholderText("Minimálně 10 znaků...");
        fireEvent.change(textarea, { target: { value: 'Student nevyhovuje podmínkám' } });
        fireEvent.click(screen.getByRole('button', { name: 'Potvrdit' }));

        await waitFor(() => {
            expect(mockUpdateStatus).toHaveBeenCalledWith(2, 'reject', {
                reason: 'Student nevyhovuje podmínkám',
                workflowStatus: 'APPLIED',
            });
        });
    });

    test('dvojklik na Potvrdit odešle zamítnutí jen jednou', async () => {
        let resolveReject;
        mockGetProfessorApps.mockResolvedValue([
            { student_practice_id: 2, student_full_name: 'Petr Svoboda', practice_title: 'Praxe 2', employer_name: 'Firma A', can_approve: true, workflow_status: 'APPLIED' }
        ]);
        mockUpdateStatus.mockImplementation(() => new Promise((resolve) => { resolveReject = resolve; }));

        renderPage();

        fireEvent.click(await screen.findByRole('button', { name: 'Zamítnout' }));
        fireEvent.change(screen.getByPlaceholderText("Minimálně 10 znaků..."), {
            target: { value: 'Student nevyhovuje podmínkám' },
        });
        const confirm = screen.getByRole('button', { name: 'Potvrdit' });
        fireEvent.click(confirm);
        fireEvent.click(confirm);

        expect(mockUpdateStatus).toHaveBeenCalledTimes(1);
        resolveReject({ workflow_status: 'REJECTED' });
        await waitFor(() => expect(mockAddMessage).toHaveBeenCalledWith('Přihláška byla zamítnuta', 'S'));
        expect(mockUpdateStatus).toHaveBeenCalledTimes(1);
    });

    test('load failure is not presented as an empty list', async () => {
        mockGetProfessorApps.mockRejectedValue(new Error('network unavailable'));
        renderPage();
        expect(await screen.findByRole('alert')).toBeInTheDocument();
        expect(screen.queryByText("Zatím nemáte žádné data k zobrazení.")).not.toBeInTheDocument();
    });

    test('latest applications request wins', async () => {
        let resolveOld;
        let resolveNew;
        mockGetProfessorApps
            .mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }))
            .mockImplementationOnce(() => new Promise((resolve) => { resolveNew = resolve; }));
        const { rerender } = renderPage();
        const otherUser = new User();
        otherUser.setUser({ role: 'VY', user_id: 2, username: 'other', email: 'other@test.cz' });
        useUser.mockReturnValue({ user: otherUser });
        rerender(<MemoryRouter><PrihlaskyPage /></MemoryRouter>);
        resolveNew([{ student_practice_id: 2, student_full_name: 'Nový', practice_title: 'Praxe', employer_name: 'Firma' }]);
        await screen.findByText('Nový');
        resolveOld([{ student_practice_id: 1, student_full_name: 'Starý', practice_title: 'Praxe', employer_name: 'Firma' }]);
        await waitFor(() => expect(screen.queryByText('Starý')).not.toBeInTheDocument());
        expect(screen.getByText('Nový')).toBeInTheDocument();
    });
});
