import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import StudentApplicationCard from './StudentApplicationCard';

// Mock useNavigate
const mockedUsedNavigate = jest.fn();
jest.mock('react-router-dom', () => ({
   ...jest.requireActual('react-router-dom'),
  useNavigate: () => mockedUsedNavigate,
}));


describe('StudentApplicationCard', () => {
    const mockEntity = {
        practice_id: 123,
        practice_title: 'Vývojář Reactu',
        application_date: '01.01.2026',
        company_logo: 'https://example.com/logo.png',
        workflow_status: 'PENDING',
        workflow_status_label: 'Čeká na schválení'
    };

    test('renders application details correctly', () => {
        render(
            <MemoryRouter>
                <StudentApplicationCard entity={mockEntity} />
            </MemoryRouter>
        );

        expect(screen.getByText('Vývojář Reactu')).toBeInTheDocument();
        expect(screen.getByText(/01.01.2026/)).toBeInTheDocument();
        expect(screen.getByText("Čeká na schválení")).toBeInTheDocument();
    });

    test('renders approved status correctly', () => {
        const approvedEntity = {
            ...mockEntity,
            workflow_status: 'APPROVED',
            workflow_status_label: 'Schváleno'
        };
        render(
            <MemoryRouter>
                <StudentApplicationCard entity={approvedEntity} />
            </MemoryRouter>
        );

        expect(screen.getByText("Schváleno")).toBeInTheDocument();
    });

    test('renders rejected status correctly', () => {
        const rejectedEntity = {
            ...mockEntity,
            workflow_status: 'REJECTED',
            workflow_status_label: 'Zamítnuto'
        };
        render(
            <MemoryRouter>
                <StudentApplicationCard entity={rejectedEntity} />
            </MemoryRouter>
        );

        expect(screen.getByText("Přihláška na praxi odmítnuta")).toBeInTheDocument();
    });

    test('navigates to detail page on click', () => {
        render(
            <MemoryRouter>
                <StudentApplicationCard entity={mockEntity} />
            </MemoryRouter>
        );

        fireEvent.click(screen.getByText('Vývojář Reactu'));

        expect(mockedUsedNavigate).toHaveBeenCalledWith('/nabidka/123');
    });

    test('vlastní SP (student_practice_id) otevírá kartu praxes, ne katalog', () => {
        render(
            <MemoryRouter>
                <StudentApplicationCard
                    entity={{ ...mockEntity, student_practice_id: 77 }}
                />
            </MemoryRouter>
        );

        fireEvent.click(screen.getByText('Vývojář Reactu'));

        expect(mockedUsedNavigate).toHaveBeenCalledWith('/karta-praxe/77');
        expect(mockedUsedNavigate).not.toHaveBeenCalledWith('/nabidka/123');
    });

    test('bez workflow_status se badge nezobrazuje (žádný chybný Neznámý)', () => {
        render(
            <MemoryRouter>
                <StudentApplicationCard
                    entity={{ ...mockEntity, workflow_status: undefined }}
                />
            </MemoryRouter>
        );

        expect(screen.queryByText("Neznámý")).not.toBeInTheDocument();
        expect(screen.queryByText(/state_badge\./)).not.toBeInTheDocument();
    });

    test('zkrácený název praxe má tooltip s plným názvem (A-L5-07)', () => {
        render(
            <MemoryRouter>
                <StudentApplicationCard entity={mockEntity} />
            </MemoryRouter>
        );

        expect(screen.getByTitle('Vývojář Reactu')).toHaveAttribute('title', 'Vývojář Reactu');
    });
});
