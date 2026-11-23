import { renderHook } from '@testing-library/react';
import { useExportAPI } from './exportAPI';

// Vzor: notificationAPI.test.js / SpravaStaziPage.test.js — hook volaný přes
// renderHook, sdílený api klient mockovaný přes useApi.
jest.mock('@hooks/useApi', () => ({
    useApi: jest.fn(),
}));

const { useApi } = require('@hooks/useApi');

describe('exportAPI', () => {
    let api;
    let clickedDownload;

    beforeEach(() => {
        jest.clearAllMocks();
        api = { get: jest.fn() };
        useApi.mockReturnValue(api);

        window.URL.createObjectURL = jest.fn(() => 'blob:export');
        window.URL.revokeObjectURL = jest.fn();

        // Zachytí jméno souboru z dočasného <a download>.
        clickedDownload = undefined;
        jest.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () {
            clickedDownload = this.download;
        });
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    const renderExportAPI = () => {
        const { result } = renderHook(() => useExportAPI());
        return result.current;
    };

    describe('downloadExport', () => {
        test('stahuje blob z /export/download/<id>/ a uloží soubor z Content-Disposition', async () => {
            api.get.mockResolvedValue({
                data: new Blob(['obsah exportu']),
                headers: { 'content-disposition': 'attachment; filename="praxe_export.xlsx"' },
            });

            const { downloadExport } = renderExportAPI();
            const filename = await downloadExport('abc-123');

            expect(api.get).toHaveBeenCalledWith('/export/download/abc-123/', {
                responseType: 'blob',
            });
            expect(window.URL.createObjectURL).toHaveBeenCalledTimes(1);
            expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledTimes(1);
            expect(clickedDownload).toBe('praxe_export.xlsx');
            expect(filename).toBe('praxe_export.xlsx');
            expect(window.URL.revokeObjectURL).toHaveBeenCalledWith('blob:export');
        });

        test('bez Content-Disposition použije fallback export-<id>', async () => {
            api.get.mockResolvedValue({ data: new Blob(['x']), headers: {} });

            const { downloadExport } = renderExportAPI();
            const filename = await downloadExport('abc-123');

            expect(filename).toBe('export-abc-123');
            expect(clickedDownload).toBe('export-abc-123');
        });

        test('preferuje filename* s UTF-8 kódováním', async () => {
            api.get.mockResolvedValue({
                data: new Blob(['x']),
                headers: {
                    'content-disposition': "attachment; filename*=UTF-8''praxe%20export.xlsx",
                },
            });

            const { downloadExport } = renderExportAPI();
            const filename = await downloadExport('abc-123');

            expect(filename).toBe('praxe export.xlsx');
        });

        test('neplatný filename* nespadne na fallback regex chytající filename*=', async () => {
            api.get.mockResolvedValue({
                data: new Blob(['x']),
                headers: {
                    // Nevalidní percent-encoding → decodeURIComponent vyhodí chybu.
                    'content-disposition': "attachment; filename*=UTF-8''%E0%A4%A",
                },
            });

            const { downloadExport } = renderExportAPI();
            const filename = await downloadExport('abc-123');

            expect(filename).toBe('export-abc-123');
            expect(clickedDownload).toBe('export-abc-123');
        });

        test('chyba s blob tělem předá text serveru do error.details', async () => {
            const payload = JSON.stringify({ detail: 'Export již vypršel.' });
            const errorBlob = new Blob([payload], { type: 'application/json' });
            // jsdom v tomto prostředí nemá Blob.prototype.text (browser ho má).
            if (typeof errorBlob.text !== 'function') {
                errorBlob.text = () => Promise.resolve(payload);
            }
            api.get.mockRejectedValue({ response: { data: errorBlob } });

            const { downloadExport } = renderExportAPI();

            await expect(downloadExport('abc-123')).rejects.toMatchObject({
                details: 'Export již vypršel.',
            });
            expect(window.URL.createObjectURL).not.toHaveBeenCalled();
            expect(HTMLAnchorElement.prototype.click).not.toHaveBeenCalled();
        });
    });
});
