import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import NotificationsPage from './NotificationsPage';
import { useNotificationAPI } from '@api/notification/notificationAPI';
import { useExportAPI } from '@api/export/exportAPI';
import { useMessage } from '@hooks/MessageContext';

jest.mock('@api/notification/notificationAPI');
jest.mock('@api/export/exportAPI', () => ({
    ...jest.requireActual('@api/export/exportAPI'),
    useExportAPI: jest.fn(),
}));
jest.mock('@hooks/MessageContext');
jest.mock('@core/Button/BackButton', () => () => null);

const mockNavigate = jest.fn();
jest.mock('react-router-dom', () => ({
    ...jest.requireActual('react-router-dom'),
    useNavigate: () => mockNavigate,
}));

const buildNotifications = () => ([
    {
        id: 1,
        verb: 'EXPORT_READY',
        message: 'Váš export dat je připraven ke stažení.',
        url: '/api/export/download/abc-123/',
        is_read: false,
        notification_type: 4,
        created_at: '2026-11-20T10:00:00Z',
    },
    {
        id: 2,
        verb: 'EXPORT_READY',
        message: 'Export bez prefixu api.',
        url: '/export/download/def-456/',
        is_read: true,
        notification_type: 4,
        created_at: '2026-11-20T10:01:00Z',
    },
    {
        id: 3,
        verb: 'PRACTICE_APPROVED',
        message: 'Praxe byla schválena.',
        url: '/praxe/5',
        is_read: false,
        notification_type: 1,
        created_at: '2026-11-20T10:02:00Z',
    },
    {
        id: 4,
        verb: 'DOCUMENT_UPLOADED',
        message: 'Byl nahrán dokument.',
        url: '',
        is_read: true,
        notification_type: 1,
        created_at: '2026-11-20T10:03:00Z',
    },
    {
        id: 5,
        verb: 'EVALUATION_REQUESTED',
        message: 'Byli jste vyzváni k hodnocení praxe.',
        url: '',
        is_read: true,
        notification_type: 2,
        created_at: '2026-11-20T10:04:00Z',
    },
]);

const mockAddMessage = jest.fn();
const mockDownloadExport = jest.fn();
let markAsRead;
let markAllAsRead;

const renderPage = () => render(
    <MemoryRouter>
        <NotificationsPage />
    </MemoryRouter>
);

const waitForList = async () => {
    await screen.findByText('Váš export dat je připraven ke stažení.');
};

beforeEach(() => {
    jest.clearAllMocks();
    markAsRead = jest.fn().mockResolvedValue({});
    markAllAsRead = jest.fn().mockResolvedValue({});
    useNotificationAPI.mockReturnValue({
        getNotifications: jest.fn().mockResolvedValue({ results: buildNotifications() }),
        markAsRead,
        markAllAsRead,
    });
    mockDownloadExport.mockResolvedValue('praxe_export.xlsx');
    useExportAPI.mockReturnValue({ downloadExport: mockDownloadExport });
    useMessage.mockReturnValue({ addMessage: mockAddMessage });
});

describe('NotificationsPage — export z notifikace (A-L5-02 / DK-10)', () => {
    test('klik na EXPORT_READY stáhne soubor místo navigace', async () => {
        renderPage();
        await waitForList();

        fireEvent.click(screen.getByText('Váš export dat je připraven ke stažení.'));

        await waitFor(() => expect(mockDownloadExport).toHaveBeenCalledWith('abc-123'));
        expect(mockNavigate).not.toHaveBeenCalled();
        expect(markAsRead).toHaveBeenCalledWith(1);
    });

    test('export URL bez prefixu /api se také stahuje', async () => {
        renderPage();
        await waitForList();

        fireEvent.click(screen.getByText('Export bez prefixu api.'));

        await waitFor(() => expect(mockDownloadExport).toHaveBeenCalledWith('def-456'));
        expect(mockNavigate).not.toHaveBeenCalled();
    });

    test('jiná notifikace stále naviguje', async () => {
        renderPage();
        await waitForList();

        fireEvent.click(screen.getByText('Praxe byla schválena.'));

        await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith('/praxe/5'));
        expect(mockDownloadExport).not.toHaveBeenCalled();
    });

    test('chyba stažení zobrazí text serveru', async () => {
        mockDownloadExport.mockRejectedValue({ details: 'Export již vypršel.' });
        renderPage();
        await waitForList();

        fireEvent.click(screen.getByText('Váš export dat je připraven ke stažení.'));

        await waitFor(() => expect(mockAddMessage).toHaveBeenCalledWith('Export již vypršel.', 'E'));
        expect(mockNavigate).not.toHaveBeenCalled();
    });

    test('chyba stažení bez textu serveru použije fallback', async () => {
        mockDownloadExport.mockRejectedValue({});
        renderPage();
        await waitForList();

        fireEvent.click(screen.getByText('Váš export dat je připraven ke stažení.'));

        await waitFor(() => expect(mockAddMessage).toHaveBeenCalledWith('Export se nepodařilo stáhnout', 'E'));
    });
});

describe('NotificationsPage — texty (H-07, labely verbů)', () => {
    test('„Označit vše jako přečtené“ hlásí správný text', async () => {
        renderPage();
        await waitForList();

        fireEvent.click(screen.getByRole('button', { name: /Označit vše jako přečtené/ }));

        await waitFor(() => expect(mockAddMessage).toHaveBeenCalledWith(
            'Všechna oznámení byla označena jako přečtená',
            'S'
        ));
        expect(mockAddMessage).not.toHaveBeenCalledWith('Uložit', 'S');
    });

    test('nové verby mají české popisky', async () => {
        renderPage();
        await waitForList();

        expect(screen.getByText('Nahrán dokument')).toBeInTheDocument();
        expect(screen.getByText('Výzva k hodnocení praxe')).toBeInTheDocument();
    });
});
