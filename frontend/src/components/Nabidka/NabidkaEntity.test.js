/**
 * WP-6 — A-L1-10: karta nabídky zobrazuje lokalitu z `city` (fallback adresa
 * zaměstnavatele, jinak „Není uvedeno").
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import NabidkaEntity from './NabidkaEntity';

jest.mock('@api/nabidka/nabidkaAPI', () => ({
    useNabidkaAPI: () => ({ toggleFavorite: jest.fn() }),
}));
jest.mock('@hooks/UserProvider', () => ({
    useUser: () => ({
        user: {
            isStudent: () => false,
            isDepartmentMg: () => false,
            isAdmin: () => false,
            isOrganizationUser: () => false,
            favorite_practices: [],
        },
        setUser: jest.fn(),
    }),
}));

const baseEntity = {
    practice_id: 1,
    title: 'Nabídka',
    description: 'Popis',
    start_date: '01.01.2026',
    end_date: '01.06.2026',
    available_positions: 2,
    approved_applications: 1,
};

const renderCard = (entity) =>
    render(
        <MemoryRouter>
            <NabidkaEntity entity={entity} />
        </MemoryRouter>
    );

describe('NabidkaEntity — místo konání (A-L1-10)', () => {
    test('použije city, když je vyplněné', () => {
        renderCard({ ...baseEntity, city: 'Ústí nad Labem', employer: { address: 'Praha' } });

        expect(screen.getByText('Místo konání: Ústí nad Labem')).toBeInTheDocument();
    });

    test('bez city použije adresu zaměstnavatele', () => {
        renderCard({ ...baseEntity, employer: { address: 'Praha 2' } });

        expect(screen.getByText('Místo konání: Praha 2')).toBeInTheDocument();
    });

    test('bez city i adresy zobrazí „Není uvedeno"', () => {
        renderCard({ ...baseEntity });

        expect(screen.getByText('Místo konání: Není uvedeno')).toBeInTheDocument();
    });
});
