import { useCallback, useMemo } from "react";
import { useApi } from "@hooks/useApi";

// Notifikace EXPORT_READY nese URL `/api/export/download/<id>/` (i bez prefixu
// `/api`). Takovou URL nesmíme otevírat jako SPA cestu — soubor stahujeme přes
// API s Bearer tokenem (endpoint je jen pro authenticated klienty).
const EXPORT_DOWNLOAD_URL_RE =
    /^(?:https?:\/\/[^/]+)?\/?(?:api\/)?export\/download\/([^/?#]+)\/?(?:\?.*)?$/i;

/**
 * Vrátí export_id z URL notifikace, pokud jde o stažení exportu, jinak null.
 */
export const getExportIdFromUrl = (url) => {
    if (typeof url !== "string") return null;
    const match = url.match(EXPORT_DOWNLOAD_URL_RE);
    return match ? match[1] : null;
};

const getFilenameFromContentDisposition = (contentDisposition, exportId) => {
    if (typeof contentDisposition === "string") {
        const utf8Match = contentDisposition.match(/filename\*=UTF-8''([^;]+)/i);
        if (utf8Match) {
            try {
                return decodeURIComponent(utf8Match[1].trim());
            } catch {
                // Neplatné kódování — zkusí se běžný filename níže.
            }
        }
        const match = contentDisposition.match(/filename=(?!\*)"?([^";]+)"?/i);
        if (match) return match[1].trim();
    }
    return `export-${exportId}`;
};

const saveBlobAsFile = (blob, filename) => {
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.URL.revokeObjectURL(url);
};

const withServerErrorMessage = async (error) => {
    // Při responseType 'blob' je i chybové tělo Blob — načteme z něj `detail`,
    // aby getApiErrorMessage mohl zobrazit text serveru.
    const data = error?.response?.data;
    if (!error?.details && data instanceof Blob) {
        try {
            const text = await data.text();
            const payload = JSON.parse(text);
            if (payload && typeof payload.detail === "string") {
                error.details = payload.detail;
            }
        } catch {
            // Tělo není JSON — ponecháme původní chybu.
        }
    }
    return error;
};

export const useExportAPI = () => {
    const api = useApi();

    const downloadExport = useCallback(
        async (exportId) => {
            try {
                const response = await api.get(`/export/download/${exportId}/`, {
                    responseType: "blob",
                });
                const blob = response.data instanceof Blob
                    ? response.data
                    : new Blob([response.data]);
                const filename = getFilenameFromContentDisposition(
                    response.headers?.["content-disposition"],
                    exportId
                );
                saveBlobAsFile(blob, filename);
                return filename;
            } catch (error) {
                throw await withServerErrorMessage(error);
            }
        },
        [api]
    );

    return useMemo(() => ({ downloadExport }), [downloadExport]);
};
