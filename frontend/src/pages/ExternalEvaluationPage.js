import React, { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import Container from "@core/Container/Container";
import Headings from "@core/Text/Headings";
import Paragraph from "@components/core/Text/Paragraph";
import { useApi } from "@hooks/useApi";
import { buildFormData } from "@utils/formDataUtils";
import getApiErrorMessage from "@utils/apiErrorUtils";

const INVALID_LINK_MESSAGE = "Odkaz je neplatný nebo vypršel.";
const LOAD_FALLBACK_MESSAGE =
  "Hodnocení se nepodařilo načíst. Zkuste to prosím znovu.";
const SUBMIT_FALLBACK_MESSAGE =
  "Hodnocení se nepodařilo odeslat. Zkuste to prosím znovu.";
const USED_DETAIL_RE = /už bylo odesláno/i;

// Backend posílá datum přes FormattedDateField jako "DD.MM.YYYY".
const formatDate = (value) => {
  if (!value) return "";
  return String(value);
};

const formatDateRange = (start, end) => {
  const from = formatDate(start);
  const to = formatDate(end);
  if (!from && !to) return "—";
  if (!from) return to;
  if (!to) return from;
  return `${from} – ${to}`;
};

const getServerDetail = (error) => {
  if (typeof error?.details === "string") return error.details;
  if (typeof error?.responseData?.detail === "string") {
    return error.responseData.detail;
  }
  return "";
};

// Neplatný/expirovaný odkaz je 400/404; použité hodnocení backend pozná
// textem detailu (případně 409). Výpadek serveru (0/5xx) nesmí tvrdit,
// že odkaz je neplatný.
const getLoadErrorMessage = (error) => {
  const detail = getServerDetail(error);
  if (detail && USED_DETAIL_RE.test(detail)) return detail;
  if (error?.status === 409) return detail || "Hodnocení už bylo odesláno.";
  if (error?.status === 400 || error?.status === 404) return INVALID_LINK_MESSAGE;
  return LOAD_FALLBACK_MESSAGE;
};

// R-10: veřejná stránka pro externího mentora individuální praxe.
// Otevírá se z odkazu v e-mailu bez přihlášení, proto tu není žádný
// role guard ani přesměrování na login — endpoint je AllowAny.
export default function ExternalEvaluationPage() {
  const { token } = useParams();
  const api = useApi();

  const [entity, setEntity] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");

  const [submitted, setSubmitted] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState("");

  const [formData, setFormData] = useState({
    expertise_rating: 5,
    expertise_comment: "",
    communication_rating: 5,
    communication_comment: "",
    initiative_rating: 5,
    initiative_comment: "",
    overall_comment: "",
  });

  const [pdfFile, setPdfFile] = useState(null);
  const [pdfError, setPdfError] = useState("");

  useEffect(() => {
    let active = true;

    const fetchEntity = async () => {
      try {
        const response = await api.get(
          `/student-practices/external-evaluation/${token}/`,
        );
        if (active) setEntity(response.data);
      } catch (error) {
        // Backend vrací český `detail` (neplatný/expirovaný vs. už odeslané).
        if (active) setLoadError(getLoadErrorMessage(error));
      } finally {
        if (active) setLoading(false);
      }
    };

    fetchEntity();
    return () => {
      active = false;
    };
  }, [token, api]);

  const handleRatingChange = (category, value) => {
    setFormData((prev) => ({
      ...prev,
      [category]: parseInt(value, 10),
    }));
  };

  const handleTextChange = (e) => {
    const { name, value } = e.target;
    setFormData((prev) => ({
      ...prev,
      [name]: value,
    }));
  };

  const handleFileChange = (e) => {
    const file = e.target.files[0];
    setPdfError("");
    if (!file) {
      setPdfFile(null);
      return;
    }
    const isPdf =
      file.type === "application/pdf" || file.name.toLowerCase().endsWith(".pdf");
    if (!isPdf) {
      setPdfError("Povolený formát je pouze PDF");
      setPdfFile(null);
      e.target.value = "";
      return;
    }
    setPdfFile(file);
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    setSubmitError("");
    if (pdfError) return;

    if (!pdfFile) {
      setPdfError("Nahrání podepsaného hodnotícího archu je povinné");
      return;
    }
    setSubmitting(true);

    try {
      const payload = buildFormData({
        ...formData,
        pdf_file: pdfFile,
      });
      // Content-Type s boundary nastaví prohlížeč sám; ruční hlavička
      // "multipart/form-data" bez boundary vede k PARSE_ERROR.
      await api.post(
        `/student-practices/external-evaluation/${token}/`,
        payload,
      );
      setSubmitted(true);
    } catch (error) {
      setSubmitError(getApiErrorMessage(error, SUBMIT_FALLBACK_MESSAGE));
    } finally {
      setSubmitting(false);
    }
  };

  const renderHeader = () => (
    <Headings sizeTag="h2" property="text-2xl font-bold mb-6">
      {"Hodnocení individuální praxe"}
    </Headings>
  );

  if (loading) {
    return (
      <div className="page-container" style={{ maxWidth: "800px", margin: "0 auto" }}>
        <Container property="bg-white mt-4 p-8 rounded-lg shadow-sm">
          {renderHeader()}
          <Paragraph property="text-gray-500">{"Načítání..."}</Paragraph>
        </Container>
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="page-container" style={{ maxWidth: "800px", margin: "0 auto" }}>
        <Container property="bg-white mt-4 p-8 rounded-lg shadow-sm">
          {renderHeader()}
          <div role="alert">
            <Paragraph property="text-red-600 font-medium">{loadError}</Paragraph>
          </div>
        </Container>
      </div>
    );
  }

  if (submitted) {
    return (
      <div className="page-container" style={{ maxWidth: "800px", margin: "0 auto" }}>
        <Container property="bg-white mt-4 p-8 rounded-lg shadow-sm">
          {renderHeader()}
          <div role="status">
            <Paragraph property="text-green-700 font-medium">
              {"Hodnocení bylo odesláno. Děkujeme."}
            </Paragraph>
          </div>
        </Container>
      </div>
    );
  }

  return (
    <div className="page-container" style={{ maxWidth: "800px", margin: "0 auto" }}>
      <Container property="bg-white mt-4 p-8 rounded-lg shadow-sm">
        {renderHeader()}

        <Container property="bg-gray-50 border border-gray-200 rounded-lg p-4 mb-6">
          <Paragraph property="text-sm text-gray-600">{"Název praxe"}</Paragraph>
          <Paragraph property="font-semibold mb-3">
            {entity?.practice_title || "—"}
          </Paragraph>

          <Paragraph property="text-sm text-gray-600">{"Student"}</Paragraph>
          <Paragraph property="font-semibold mb-3">
            {entity?.student_name || "—"}
          </Paragraph>

          <Paragraph property="text-sm text-gray-600">{"Firma"}</Paragraph>
          <Paragraph property="font-semibold mb-3">
            {entity?.employer_name || "—"}
          </Paragraph>

          <Paragraph property="text-sm text-gray-600">{"Kontaktní osoba"}</Paragraph>
          <Paragraph property="font-semibold mb-3">
            {entity?.contact_name || "—"}
          </Paragraph>

          <Paragraph property="text-sm text-gray-600">{"Termín praxe"}</Paragraph>
          <Paragraph property="font-semibold">
            {formatDateRange(entity?.start_date, entity?.end_date)}
          </Paragraph>
        </Container>

        {submitError && (
          <div role="alert" className="mb-6">
            <Paragraph property="text-red-600 font-medium">{submitError}</Paragraph>
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-6">
          {/* Odbornost */}
          <div className="border-b pb-4">
            <label htmlFor="external-expertise-rating" className="block font-semibold mb-2">
              {"Odbornost"}
            </label>
            <div className="flex items-center space-x-4">
              <input
                id="external-expertise-rating"
                type="range"
                min="1"
                max="5"
                value={formData.expertise_rating}
                onChange={(e) => handleRatingChange("expertise_rating", e.target.value)}
                className="w-full accent-blue-600"
              />
              <span className="font-bold text-lg w-8">{formData.expertise_rating}</span>
            </div>
            <textarea
              name="expertise_comment"
              aria-label="Odbornost – komentář"
              value={formData.expertise_comment}
              onChange={handleTextChange}
              placeholder={"Komentář k odbornosti"}
              rows={2}
              className="w-full mt-2 p-2 border rounded-md"
            />
          </div>

          {/* Komunikace */}
          <div className="border-b pb-4">
            <label htmlFor="external-communication-rating" className="block font-semibold mb-2">
              {"Komunikace"}
            </label>
            <div className="flex items-center space-x-4">
              <input
                id="external-communication-rating"
                type="range"
                min="1"
                max="5"
                value={formData.communication_rating}
                onChange={(e) => handleRatingChange("communication_rating", e.target.value)}
                className="w-full accent-blue-600"
              />
              <span className="font-bold text-lg w-8">{formData.communication_rating}</span>
            </div>
            <textarea
              name="communication_comment"
              aria-label="Komunikace – komentář"
              value={formData.communication_comment}
              onChange={handleTextChange}
              placeholder={"Komentář ke komunikaci"}
              rows={2}
              className="w-full mt-2 p-2 border rounded-md"
            />
          </div>

          {/* Iniciativa */}
          <div className="border-b pb-4">
            <label htmlFor="external-initiative-rating" className="block font-semibold mb-2">
              {"Iniciativa"}
            </label>
            <div className="flex items-center space-x-4">
              <input
                id="external-initiative-rating"
                type="range"
                min="1"
                max="5"
                value={formData.initiative_rating}
                onChange={(e) => handleRatingChange("initiative_rating", e.target.value)}
                className="w-full accent-blue-600"
              />
              <span className="font-bold text-lg w-8">{formData.initiative_rating}</span>
            </div>
            <textarea
              name="initiative_comment"
              aria-label="Iniciativa – komentář"
              value={formData.initiative_comment}
              onChange={handleTextChange}
              placeholder={"Komentář k iniciativě"}
              rows={2}
              className="w-full mt-2 p-2 border rounded-md"
            />
          </div>

          {/* Celkový komentář */}
          <div>
            <label htmlFor="external-overall-comment" className="block font-semibold mb-2">
              {"Celkové hodnocení"}
            </label>
            <textarea
              id="external-overall-comment"
              name="overall_comment"
              aria-label="Celkové hodnocení"
              value={formData.overall_comment}
              onChange={handleTextChange}
              placeholder={"Celkový komentář"}
              rows={3}
              className="w-full p-2 border rounded-md"
            />
          </div>

          {/* PDF Upload */}
          <div>
            <label htmlFor="external-evaluation-pdf" className="block font-semibold mb-2">
              {"Podepsaný hodnotící arch (PDF)"}
            </label>
            <input
              id="external-evaluation-pdf"
              type="file"
              accept=".pdf"
              onChange={handleFileChange}
              className="block w-full text-sm text-gray-700 file:mr-4 file:py-2 file:px-4 file:rounded-lg file:border-0 file:text-sm file:font-semibold file:bg-blue-50 file:text-blue-700 hover:file:bg-blue-100"
            />
            {pdfError && (
              <Paragraph property="text-red-600 text-sm mt-2">{pdfError}</Paragraph>
            )}
            {pdfFile && (
              <Paragraph property="text-green-700 text-sm mt-2">
                {"Vybrán soubor"}: {pdfFile.name}
              </Paragraph>
            )}
          </div>

          <div className="flex justify-end space-x-4 pt-4">
            <button
              type="submit"
              disabled={submitting || !!pdfError}
              className="bg-blue-600 hover:bg-blue-700 text-white px-6 py-2 rounded-lg font-medium transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {submitting ? "Odesílám..." : "Odeslat evaluaci"}
            </button>
          </div>
        </form>
      </Container>
    </div>
  );
}
