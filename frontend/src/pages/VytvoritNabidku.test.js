import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import VytvoritNabidku from './VytvoritNabidku';
import { useNabidkaAPI } from '@api/nabidka/nabidkaAPI';
import { useUserAPI } from '@api/user/userAPI';
import { useCodeListAPI } from '@api/code_list/code_listAPI';
import { useMessage } from '@hooks/MessageContext';


// Mock hooks
jest.mock('@api/nabidka/nabidkaAPI');
jest.mock('@api/user/userAPI');
jest.mock('@api/code_list/code_listAPI');
jest.mock('@hooks/MessageContext');

// Mock navigation
const mockNavigate = jest.fn();
jest.mock('react-router-dom', () => ({
    ...jest.requireActual('react-router-dom'),
    useNavigate: () => mockNavigate
}));

// Mock child components
jest.mock('@components/Forms/NabidkaForm', () => ({ handleSubmit, handleChange, formData }) => (
    <div data-testid="nabidka-form">
        <button onClick={() => handleChange({
            start_date: '01.01.2025',
            coefficient: '1.0',
            contact_user: 10,
            subject_id: 1,
            available_positions: 5,
            title: 'Test Title',
            description: 'Test Desc',
            responsibilities: 'Test Resp',
            // BL-07/PBUG-01: povinná pole dle PracticeSerializer (required=True)
            mentor_name: 'Test Mentor',
            contact_email: 'mentor@test.com'
        })}>
            Set All Data
        </button>
        <button onClick={() => handleSubmit()}>Create</button>
        <span data-testid="end-date">{formData.end_date}</span>
    </div>
));
jest.mock('@core/Button/BackButton', () => () => <button>Back</button>);

describe('VytvoritNabidku', () => {
    const mockCreateNabidka = jest.fn();
    const mockCalculateEndDate = jest.fn();
    const mockGetUniqueSubjects = jest.fn();
    const mockGetOrganizationUsers = jest.fn();
    const mockAddMessage = jest.fn();

    beforeEach(() => {
        useNabidkaAPI.mockReturnValue({
            createNabidka: mockCreateNabidka,
            calculateEndDate: mockCalculateEndDate
        });
        useUserAPI.mockReturnValue({
            getOrganizationUsers: mockGetOrganizationUsers
        });
        useCodeListAPI.mockReturnValue({
            getUniqueSubjects: mockGetUniqueSubjects
        });
        useMessage.mockReturnValue({ addMessage: mockAddMessage });

        // Default mock resolutions
        mockGetUniqueSubjects.mockResolvedValue([{ label: 'Math', value: 1 }]);
        mockGetOrganizationUsers.mockResolvedValue([{ label: 'Boss', value: 10 }]);
    });

    afterEach(() => {
        jest.clearAllMocks();
    });

    test('initializes data on mount', async () => {
        render(
            <MemoryRouter>
                <VytvoritNabidku />
            </MemoryRouter>
        );

        await waitFor(() => {
            expect(mockGetUniqueSubjects).toHaveBeenCalled();
        });
        await waitFor(() => {
            expect(mockGetOrganizationUsers).toHaveBeenCalled();
        });
    });

    test('calculates end date when start date and coefficient change', async () => {
        mockCalculateEndDate.mockResolvedValue('01.06.2025');

        render(
            <MemoryRouter>
                <VytvoritNabidku />
            </MemoryRouter>
        );

        await waitFor(() => {
            expect(screen.getByTestId('nabidka-form')).toBeInTheDocument();
        });

        fireEvent.click(screen.getByText('Set All Data'));

        await waitFor(() => {
            expect(mockCalculateEndDate).toHaveBeenCalledWith('01.01.2025', '1.0');
        });
        await waitFor(() => {
            expect(screen.getByTestId('end-date')).toHaveTextContent('01.06.2025');
        });
    });

    test('handles successful creation', async () => {
        mockCreateNabidka.mockResolvedValue({ id: 100 });

        render(
            <MemoryRouter>
                <VytvoritNabidku />
            </MemoryRouter>
        );

        await waitFor(() => {
            expect(screen.getByTestId('nabidka-form')).toBeInTheDocument();
        });

        fireEvent.click(screen.getByText('Set All Data'));

        // Wait for state to settle
        await waitFor(() => {
            expect(mockCalculateEndDate).toHaveBeenCalled();
        });

        fireEvent.click(screen.getByText('Create'));

        await waitFor(() => {
            expect(mockCreateNabidka).toHaveBeenCalled();
        });
        await waitFor(() => {
            expect(mockNavigate).toHaveBeenCalledWith(-1);
        });
    });

    test('po úspěšném vytvoření zobrazí potvrzovací toast (A-L1-06/H-02)', async () => {
        mockCreateNabidka.mockResolvedValue({ id: 100 });

        render(
            <MemoryRouter>
                <VytvoritNabidku />
            </MemoryRouter>
        );

        await waitFor(() => {
            expect(screen.getByTestId('nabidka-form')).toBeInTheDocument();
        });

        fireEvent.click(screen.getByText('Set All Data'));
        await waitFor(() => {
            expect(mockCalculateEndDate).toHaveBeenCalled();
        });

        fireEvent.click(screen.getByText('Create'));

        await waitFor(() => {
            expect(mockAddMessage).toHaveBeenCalledWith("Nabídka byla úspěšně vytvořena", "S");
        });
    });

    test('double submit makes one create request', async () => {
        let finish;
        mockCreateNabidka.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
        render(<MemoryRouter><VytvoritNabidku /></MemoryRouter>);
        await screen.findByTestId('nabidka-form');
        fireEvent.click(screen.getByText('Set All Data'));
        fireEvent.click(screen.getByText('Create'));
        fireEvent.click(screen.getByText('Create'));
        await waitFor(() => expect(mockCreateNabidka).toHaveBeenCalledTimes(1));
        finish({ id: 1 });
    });

    test('handles creation failure', async () => {
        mockCreateNabidka.mockRejectedValue({
            response: { data: { detail: 'Title required' } }
        });

        render(
            <MemoryRouter>
                <VytvoritNabidku />
            </MemoryRouter>
        );

        await waitFor(() => {
            expect(screen.getByTestId('nabidka-form')).toBeInTheDocument();
        });

        fireEvent.click(screen.getByText('Set All Data'));

        await waitFor(() => {
            expect(mockCalculateEndDate).toHaveBeenCalled();
        });

        fireEvent.click(screen.getByText('Create'));

        await waitFor(() => {
            expect(mockAddMessage).toHaveBeenCalledWith('Title required', 'E');
        });
    });
});
