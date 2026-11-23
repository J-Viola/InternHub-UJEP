/**
 * WP-6 — A-L1-03 (závod fetchů při mountu), A-L1-05/R-05 (dynamické filtry)
 * a P2-1 (jediná cesta fetchů + pozdější odpověď vyhrává).
 *
 * Záměrně NEmockuje `useDebounce` — testy používají skutečný debounce
 * s fake timery, aby ověřily právě jeden request po 400 ms.
 */
import React from 'react';
import { render, screen, fireEvent, act } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import NabidkaPage from './NabidkaPage';
import { useNabidkaAPI } from '@api/nabidka/nabidkaAPI';
import { useCodeListAPI } from '@api/code_list/code_listAPI';
import { useMessage } from '@hooks/MessageContext';

let mockUrlParams = {};

jest.mock('@api/nabidka/nabidkaAPI', () => ({ useNabidkaAPI: jest.fn() }));
jest.mock('@api/code_list/code_listAPI', () => ({ useCodeListAPI: jest.fn() }));
jest.mock('@hooks/MessageContext', () => ({ useMessage: jest.fn() }));
jest.mock('@hooks/UserProvider', () => ({
    useUser: () => ({ user: null }),
}));
jest.mock('@hooks/SearchParams', () => ({
    useCurrentUrl: () => '/nabidka',
    useSetParams: () => jest.fn(),
    useFullUrl: () => 'http://localhost/nabidka',
    useClearParams: () => jest.fn(),
    useStripParams: () => jest.fn(() => mockUrlParams),
    makeQuery: () => '',
}));
jest.mock('@components/Nabidka/NabidkaEntity', () => ({ entity }) => (
    <div data-testid="nabidka-entity">{entity.title}</div>
));
jest.mock('@components/core/Pagination', () => () => null);

const flush = async () => {
    await act(async () => {
        await Promise.resolve();
    });
};

const advance = async (ms = 400) => {
    await act(async () => {
        jest.advanceTimersByTime(ms);
    });
};

describe('NabidkaPage — filtry z URL a dynamické načítání', () => {
    const mockGetNabidky = jest.fn();
    const mockGetUniqueLocations = jest.fn();
    const mockGetUniqueSubjects = jest.fn();

    beforeEach(() => {
        jest.useFakeTimers();
        mockUrlParams = {};
        useNabidkaAPI.mockReturnValue({ getNabidky: mockGetNabidky });
        useCodeListAPI.mockReturnValue({
            getUniqueLocations: mockGetUniqueLocations,
            getUniqueSubjects: mockGetUniqueSubjects,
        });
        useMessage.mockReturnValue({ addMessage: jest.fn() });

        mockGetNabidky.mockResolvedValue({ results: [], count: 0 });
        mockGetUniqueLocations.mockResolvedValue(['Praha', 'Brno']);
        mockGetUniqueSubjects.mockResolvedValue([{ value: '5', label: 'AT praxe' }]);
    });

    afterEach(() => {
        jest.clearAllMocks();
        jest.useRealTimers();
    });

    const renderPage = () =>
        render(
            <MemoryRouter>
                <NabidkaPage />
            </MemoryRouter>
        );

    test('mount s ?subject=5 provede jediný fetch s filtrem i po 400 ms (A-L1-03)', async () => {
        mockUrlParams = { subject: '5' };

        renderPage();
        await flush();

        expect(mockGetNabidky).toHaveBeenCalledTimes(1);
        expect(mockGetNabidky).toHaveBeenCalledWith(
            expect.objectContaining({ subject: '5', page: 1 })
        );

        await advance(400);

        expect(mockGetNabidky).toHaveBeenCalledTimes(1);
    });

    test('změna filtru provede právě jeden request (A-L1-05)', async () => {
        renderPage();
        await flush();
        expect(mockGetNabidky).toHaveBeenCalledTimes(1);

        fireEvent.change(screen.getByLabelText(/Lokalita/), { target: { value: 'Praha' } });
        await advance(400);

        expect(mockGetNabidky).toHaveBeenCalledTimes(2);
        expect(mockGetNabidky).toHaveBeenLastCalledWith(
            expect.objectContaining({ city: 'Praha', page: 1 })
        );
    });

    test('„Zrušit všechny filtry" provede právě jeden request až po debounce (P2-1)', async () => {
        mockUrlParams = { subject: '5' };

        renderPage();
        await flush();
        await advance(400);
        expect(mockGetNabidky).toHaveBeenCalledTimes(1);

        fireEvent.click(screen.getByText('Zrušit všechny filtry'));
        // Žádný okamžitý fetch — jediná cesta je debounce efekt.
        expect(mockGetNabidky).toHaveBeenCalledTimes(1);

        await advance(400);

        expect(mockGetNabidky).toHaveBeenCalledTimes(2);
        const lastParams = mockGetNabidky.mock.calls[mockGetNabidky.mock.calls.length - 1][0];
        expect(lastParams).not.toHaveProperty('subject');
        expect(lastParams.page).toBe(1);
    });

    test('pozdější odpověď vyhraje a starší se zahodí (P2-1)', async () => {
        let resolveStarsi;
        let resolveNovejsi;
        mockGetNabidky
            .mockResolvedValueOnce({ results: [{ practice_id: 1, title: 'Původní' }], count: 1 })
            .mockImplementationOnce(() => new Promise((resolve) => { resolveStarsi = resolve; }))
            .mockImplementationOnce(() => new Promise((resolve) => { resolveNovejsi = resolve; }));

        renderPage();
        await flush();
        expect(screen.getByText('Původní')).toBeInTheDocument();

        fireEvent.change(screen.getByLabelText(/Lokalita/), { target: { value: 'Praha' } });
        await advance(400);

        fireEvent.change(screen.getByLabelText(/Lokalita/), { target: { value: 'Brno' } });
        await advance(400);

        // Druhý (novější) request doběhne první.
        resolveNovejsi({ results: [{ practice_id: 2, title: 'Novější' }], count: 1 });
        await flush();
        expect(screen.getByText('Novější')).toBeInTheDocument();

        // Starší odpověď dorazí později a nesmí přepsat novější výsledek.
        resolveStarsi({ results: [{ practice_id: 3, title: 'Stará' }], count: 1 });
        await flush();

        expect(screen.queryByText('Stará')).not.toBeInTheDocument();
        expect(screen.getByText('Novější')).toBeInTheDocument();
    });
});
