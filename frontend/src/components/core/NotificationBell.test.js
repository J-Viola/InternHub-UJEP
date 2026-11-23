import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import NotificationBell from './NotificationBell';
import { useNotifications } from '@hooks/useNotifications';
import { useMessage } from '@hooks/MessageContext';
import { useExportAPI } from '@api/export/exportAPI';

jest.mock('@hooks/useNotifications');
jest.mock('@hooks/MessageContext');
jest.mock('@api/export/exportAPI', () => ({
    ...jest.requireActual('@api/export/exportAPI'),
    useExportAPI: jest.fn(),
}));

const mockNavigate = jest.fn();
jest.mock('react-router-dom', () => ({
    ...jest.requireActual('react-router-dom'),
    useNavigate: () => mockNavigate,
}));

const notifications = [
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
];

const mockMarkAsRead = jest.fn();
const mockDownloadExport = jest.fn();
const mockAddMessage = jest.fn();

const openBell = () => {
    fireEvent.click(screen.getByRole('button', { name: 'Oznámení' }));
};

beforeEach(() => {
    jest.clearAllMocks();
    useNotifications.mockReturnValue({
        notifications,
        unreadCount: 2,
        markAsRead: mockMarkAsRead,
        markAllAsRead: jest.fn(),
    });
    useMessage.mockReturnValue({ addMessage: mockAddMessage });
    mockDownloadExport.mockResolvedValue('praxe_export.xlsx');
    useExportAPI.mockReturnValue({ downloadExport: mockDownloadExport });
});

describe('NotificationBell — export z notifikace (A-L5-02 / DK-10)', () => {
    test('klik na EXPORT_READY stáhne soubor místo navigace', async () => {
        render(
            <MemoryRouter>
                <NotificationBell />
            </MemoryRouter>
        );
        openBell();

        fireEvent.click(screen.getByText('Váš export dat je připraven ke stažení.'));

        await waitFor(() => expect(mockDownloadExport).toHaveBeenCalledWith('abc-123'));
        expect(mockNavigate).not.toHaveBeenCalled();
        expect(mockMarkAsRead).toHaveBeenCalledWith(1);
    });

    test('export URL bez prefixu /api se také stahuje', async () => {
        render(
            <MemoryRouter>
                <NotificationBell />
            </MemoryRouter>
        );
        openBell();

        fireEvent.click(screen.getByText('Export bez prefixu api.'));

        await waitFor(() => expect(mockDownloadExport).toHaveBeenCalledWith('def-456'));
        expect(mockNavigate).not.toHaveBeenCalled();
    });

    test('chyba stažení zobrazí text serveru', async () => {
        mockDownloadExport.mockRejectedValue({ details: 'Export již vypršel.' });
        render(
            <MemoryRouter>
                <NotificationBell />
            </MemoryRouter>
        );
        openBell();

        fireEvent.click(screen.getByText('Váš export dat je připraven ke stažení.'));

        await waitFor(() => expect(mockAddMessage).toHaveBeenCalledWith('Export již vypršel.', 'E'));
        expect(mockNavigate).not.toHaveBeenCalled();
    });

    test('jiná notifikace stále naviguje', async () => {
        render(
            <MemoryRouter>
                <NotificationBell />
            </MemoryRouter>
        );
        openBell();

        fireEvent.click(screen.getByText('Praxe byla schválena.'));

        await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith('/praxe/5'));
        expect(mockDownloadExport).not.toHaveBeenCalled();
    });

    test('nový verb má český popisek', () => {
        render(
            <MemoryRouter>
                <NotificationBell />
            </MemoryRouter>
        );
        openBell();

        expect(screen.getByText('Nahrán dokument')).toBeInTheDocument();
    });
});
