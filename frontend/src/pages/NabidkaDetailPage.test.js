import React from 'react';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import NabidkaDetailPage from './NabidkaDetailPage';
import { useNabidkaAPI } from '@api/nabidka/nabidkaAPI';
import { useDocumentsAPI } from '@api/documents/documentsAPI';
import { useUser } from '@hooks/UserProvider';
import { useMessage } from '@hooks/MessageContext';


// Mock hooks
jest.mock('@api/nabidka/nabidkaAPI');
jest.mock('@api/student_practice/student_practiceAPI', () => ({
  useStudentPracticeAPI: () => ({}),
}));
jest.mock('@hooks/UserProvider');
jest.mock('@hooks/MessageContext');
jest.mock('@api/documents/documentsAPI', () => ({
    useDocumentsAPI: jest.fn(),
}));


// Mock child components
jest.mock('@core/Container/PopUpCon', () => ({ onSubmit, onClose, onReject, children }) => (
    <div data-testid="popup">
        <button onClick={onSubmit}>Confirm Apply</button>
        <button onClick={onReject || onClose}>Reject</button>
        <button onClick={onClose}>Close</button>
        {children}
    </div>
));

describe('NabidkaDetailPage', () => {
    const mockGetNabidkaById = jest.fn();
    const mockApplyNabidka = jest.fn();
    const mockChangeStatus = jest.fn();
    const mockTransitionPractice = jest.fn();
    const mockUploadDocument = jest.fn();
    const mockAddMessage = jest.fn();
    const mockUser = {
        isStudent: jest.fn(),
        isProfessor: jest.fn(),
        isOrganizationUser: jest.fn(),
        isAdmin: jest.fn(),
        isDepartmentUser: jest.fn(),
        // BL-07/PBUG-BL07-07: nová akce „Zrušit nabídku" se podmíněna
        // rolí (admin / vedoucí katedry) → mock musí metodu mít.
        isDepartmentMg: jest.fn(),
    };

    const mockOffer = {
        practice_id: 1,
        title: 'Test Offer',
        description: 'Test Desc',
        responsibilities: 'Test Resp',
        employer: { address: 'Test City', employer_id: 10 },
        start_date: '01.01.2025',
        end_date: '01.06.2025',
        approval_status: 1,
        contact_user_info: { email: 'contact@test.com' }
    };

    beforeEach(() => {
        useNabidkaAPI.mockReturnValue({
            getNabidkaById: mockGetNabidkaById,
            applyNabidka: mockApplyNabidka,
            changeStatus: mockChangeStatus,
            transitionPractice: mockTransitionPractice,
        });
        useDocumentsAPI.mockReturnValue({
            uploadDocument: mockUploadDocument,
            downloadDocument: jest.fn(),
        });
        useUser.mockReturnValue({ user: mockUser });
        useMessage.mockReturnValue({ addMessage: mockAddMessage });

        mockGetNabidkaById.mockResolvedValue(mockOffer);
        mockUser.isDepartmentUser.mockReturnValue(false);
    });

    afterEach(() => {
        jest.clearAllMocks();
        jest.restoreAllMocks();
    });

    test('renders offer details', async () => {
        mockUser.isStudent.mockReturnValue(true);

        render(
            <MemoryRouter initialEntries={['/nabidka/1']}>
                <Routes>
                    <Route path="/nabidka/:id" element={<NabidkaDetailPage />} />
                </Routes>
            </MemoryRouter>
        );

        await waitFor(() => {
            expect(screen.getByText('Test Offer')).toBeInTheDocument();
        });
        expect(screen.getByText('Test Desc')).toBeInTheDocument();
        expect(screen.getByText(/Test City/)).toBeInTheDocument();
    });

    test.each([
        [{ technologies: ['React'], tools: ['Jest'], methodologies: [] }, ['React', 'Jest']],
        [['Legacy'], ['Legacy']],
    ])('renders categorized and legacy skills without crashing', async (skills, expected) => {
        mockUser.isStudent.mockReturnValue(false);
        mockUser.isProfessor.mockReturnValue(false);
        mockUser.isOrganizationUser.mockReturnValue(false);
        mockUser.isAdmin.mockReturnValue(false);
        mockGetNabidkaById.mockResolvedValue({ ...mockOffer, skills });
        render(<MemoryRouter initialEntries={['/nabidka/1']}><Routes><Route path="/nabidka/:id" element={<NabidkaDetailPage />} /></Routes></MemoryRouter>);
        for (const skill of expected) await screen.findByText(new RegExp(`#${skill}`));
    });

    test('shows apply button for student and handles submission', async () => {
        mockUser.isStudent.mockReturnValue(true);
        mockUser.isProfessor.mockReturnValue(false);
        mockUser.isOrganizationUser.mockReturnValue(false);
        mockUser.isAdmin.mockReturnValue(false);

        render(
            <MemoryRouter initialEntries={['/nabidka/1']}>
                <Routes>
                    <Route path="/nabidka/:id" element={<NabidkaDetailPage />} />
                </Routes>
            </MemoryRouter>
        );

        await waitFor(() => {
            expect(screen.getByText("Přihlásit se")).toBeInTheDocument();
        });

        fireEvent.click(screen.getByText("Přihlásit se"));
        expect(screen.getByTestId('popup')).toBeInTheDocument();

        mockApplyNabidka.mockResolvedValue({ status: 201 });
        fireEvent.click(screen.getByText('Confirm Apply'));

        await waitFor(() => {
            expect(mockApplyNabidka).toHaveBeenCalledWith({ practice: '1' });
        });
        await waitFor(() => {
            expect(mockAddMessage).toHaveBeenCalledWith("Žádost byla úspěšně odeslána", "S");
        });
    });

    test('čekající nabídku zobrazí, ale studentovi nenabídne přihlášení', async () => {
        mockUser.isStudent.mockReturnValue(true);
        mockUser.isProfessor.mockReturnValue(false);
        mockUser.isOrganizationUser.mockReturnValue(false);
        mockUser.isAdmin.mockReturnValue(false);
        mockGetNabidkaById.mockResolvedValue({
            ...mockOffer,
            approval_status: 0,
            workflow_state: 0,
        });

        render(
            <MemoryRouter initialEntries={['/nabidka/1']}>
                <Routes>
                    <Route path="/nabidka/:id" element={<NabidkaDetailPage />} />
                </Routes>
            </MemoryRouter>
        );

        await waitFor(() => {
            expect(screen.getByText('Test Offer')).toBeInTheDocument();
        });
        expect(screen.queryByText("Přihlásit se")).not.toBeInTheDocument();
    });

    test('kontaktní osoba v detailu se jmenuje „Kontaktní osoba“ (P3-2/UC11)', async () => {
        mockUser.isStudent.mockReturnValue(false);
        mockUser.isProfessor.mockReturnValue(true);
        mockUser.isOrganizationUser.mockReturnValue(false);
        mockUser.isAdmin.mockReturnValue(false);
        mockGetNabidkaById.mockResolvedValue({
            ...mockOffer,
            contact_user_info: { first_name: 'Jan', last_name: 'Novák', email: 'jan@test.com' },
        });

        render(
            <MemoryRouter initialEntries={['/nabidka/1']}>
                <Routes>
                    <Route path="/nabidka/:id" element={<NabidkaDetailPage />} />
                </Routes>
            </MemoryRouter>
        );

        expect(await screen.findByText(/Jan Novák/)).toBeInTheDocument();
        expect(screen.queryByText(/Správce inzerátu/)).not.toBeInTheDocument();
        expect(screen.getAllByText(/Kontaktní osoba/).length).toBeGreaterThan(0);
    });

    test('shows capacity in the offer header', async () => {
        mockUser.isStudent.mockReturnValue(true);
        mockUser.isProfessor.mockReturnValue(false);
        mockUser.isOrganizationUser.mockReturnValue(false);
        mockUser.isAdmin.mockReturnValue(false);
        mockGetNabidkaById.mockResolvedValue({
            ...mockOffer,
            available_positions: 2,
            approved_applications: 1,
        });

        render(
            <MemoryRouter initialEntries={['/nabidka/1']}>
                <Routes>
                    <Route path="/nabidka/:id" element={<NabidkaDetailPage />} />
                </Routes>
            </MemoryRouter>
        );

        expect(await screen.findByText('1/2 obsazeno')).toBeInTheDocument();
        expect(screen.queryByText(/Obsazenost:/)).not.toBeInTheDocument();
    });

    test('shows management buttons for organization owner', async () => {
        mockUser.isStudent.mockReturnValue(false);
        mockUser.isProfessor.mockReturnValue(false);
        mockUser.isOrganizationUser.mockReturnValue(true);
        mockUser.isAdmin.mockReturnValue(false);

        render(
            <MemoryRouter initialEntries={['/nabidka/1']}>
                <Routes>
                    <Route path="/nabidka/:id" element={<NabidkaDetailPage />} />
                </Routes>
            </MemoryRouter>
        );

        await waitFor(() => {
            expect(screen.getByText("Zobrazit přihlášené")).toBeInTheDocument();
        });
        await waitFor(() => {
            expect(screen.getByText("Upravit nabídku")).toBeInTheDocument();
        });
    });

    describe('zamítnutí obsahu inzerátu (C-01/A-L1-02)', () => {
        const pendingOffer = { ...mockOffer, approval_status: 0, workflow_state: 0 };

        const openRejectDialog = async () => {
            mockUser.isStudent.mockReturnValue(false);
            mockUser.isProfessor.mockReturnValue(true);
            mockUser.isOrganizationUser.mockReturnValue(false);
            mockUser.isAdmin.mockReturnValue(false);
            mockGetNabidkaById.mockResolvedValue(pendingOffer);

            render(
                <MemoryRouter initialEntries={['/nabidka/1']}>
                    <Routes>
                        <Route path="/nabidka/:id" element={<NabidkaDetailPage />} />
                    </Routes>
                </MemoryRouter>
            );

            const manageButton = await screen.findByText("Spravovat");
            fireEvent.click(manageButton);
            // V dialogu „Spravovat" otevře „Zamítnout" dialog s povinným důvodem.
            fireEvent.click(screen.getByText("Reject"));
            return screen.getByLabelText("Důvod zamítnutí");
        };

        test('prázdný důvod se neodešle a zobrazí chybu', async () => {
            const reasonField = await openRejectDialog();
            expect(reasonField).toHaveValue('');

            fireEvent.click(screen.getByText("Confirm Apply"));

            await waitFor(() =>
                expect(mockAddMessage).toHaveBeenCalledWith("Důvod zamítnutí je povinný.", "E")
            );
            expect(mockTransitionPractice).not.toHaveBeenCalled();
        });

        test('s důvodem zavolá transitionPractice s CONTENT_REJECTED a ukáže toast', async () => {
            const reasonField = await openRejectDialog();
            mockTransitionPractice.mockResolvedValue({ practice_id: 1 });

            fireEvent.change(reasonField, { target: { value: 'Nevhodný obsah' } });
            fireEvent.click(screen.getByText("Confirm Apply"));

            await waitFor(() =>
                expect(mockTransitionPractice).toHaveBeenCalledWith('1', 2, 'Nevhodný obsah')
            );
            await waitFor(() =>
                expect(mockAddMessage).toHaveBeenCalledWith("Nabídka byla zamítnuta", "S")
            );
            expect(mockChangeStatus).not.toHaveBeenCalled();
        });
    });

    describe('nahrání dokumentu z detailu nabídky', () => {
        const offerWithDocs = {
            ...mockOffer,
            student_practice_status: { workflow_status: 'APPROVED' },
            student_practice_documents: [{ id: 11, type: 'contract', status: 0 }],
        };

        const renderOffer = async () => {
            mockUser.isStudent.mockReturnValue(true);
            mockUser.isProfessor.mockReturnValue(false);
            mockUser.isOrganizationUser.mockReturnValue(false);
            mockUser.isAdmin.mockReturnValue(false);
            mockGetNabidkaById.mockResolvedValue(offerWithDocs);

            render(
                <MemoryRouter initialEntries={['/nabidka/1']}>
                    <Routes>
                        <Route path="/nabidka/:id" element={<NabidkaDetailPage />} />
                    </Routes>
                </MemoryRouter>
            );

            return screen.findByText("Nahrát soubor");
        };

        // Zachytí souborový input, který handleUpload vytváří mimo DOM.
        const captureFileInput = () => {
            const realCreateElement = document.createElement.bind(document);
            let fileInput = null;
            jest.spyOn(document, 'createElement').mockImplementation((tag) => {
                const element = realCreateElement(tag);
                if (tag === 'input') {
                    element.click = jest.fn();
                    fileInput = element;
                }
                return element;
            });
            return () => fileInput;
        };

        test('povolí PDF/DOC/DOCX/XLSX a po nahrání ukáže „Dokument byl nahrán"', async () => {
            const getFileInput = captureFileInput();
            mockUploadDocument.mockResolvedValue({});

            fireEvent.click(await renderOffer());

            const fileInput = getFileInput();
            expect(fileInput.accept).toBe('.pdf,.doc,.docx,.xlsx');

            const file = new File(['obsah'], 'dokument.pdf', { type: 'application/pdf' });
            await act(async () => {
                fileInput.onchange({ target: { files: [file] } });
            });

            await waitFor(() => expect(mockUploadDocument).toHaveBeenCalledWith(11, expect.anything()));
            await waitFor(() =>
                expect(mockAddMessage).toHaveBeenCalledWith("Dokument byl nahrán", "S")
            );
            expect(mockAddMessage).not.toHaveBeenCalledWith("Uložit", "S");
        });

        test('při chybě nahrání použije serverovou hlášku (getApiErrorMessage)', async () => {
            const getFileInput = captureFileInput();
            mockUploadDocument.mockRejectedValue({ details: 'Soubor je poškozený' });

            fireEvent.click(await renderOffer());

            const file = new File(['obsah'], 'dokument.pdf', { type: 'application/pdf' });
            await act(async () => {
                getFileInput().onchange({ target: { files: [file] } });
            });

            await waitFor(() =>
                expect(mockAddMessage).toHaveBeenCalledWith("Soubor je poškozený", "E")
            );
            expect(mockAddMessage).not.toHaveBeenCalledWith("Něco se pokazilo", "E");
        });
    });
});
