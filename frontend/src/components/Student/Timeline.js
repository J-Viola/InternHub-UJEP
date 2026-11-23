import React, { useEffect, useState } from "react";
import Container from "@core/Container/Container";
import Paragraph from "@components/core/Text/Paragraph";
import { useApi } from "@hooks/useApi";

function formatDate(isoString) {
  if (!isoString) return "";
  const date = new Date(isoString);
  return date.toLocaleDateString("cs-CZ", {
    day: "numeric",
    month: "long",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export default function Timeline({ studentPracticeId, currentStatus, refreshKey = 0 }) {
  const api = useApi();
  const [history, setHistory] = useState([]);
  const [loading, setLoading] = useState(true);
  const loadedPracticeId = React.useRef(null);

  useEffect(() => {
    let cancelled = false;
    const isNewPractice = loadedPracticeId.current !== studentPracticeId;
    const fetchHistory = async () => {
      if (isNewPractice) setLoading(true);
      try {
        // GET /api/student-practices/{id}/history/ (ActionLog záznamy).
        // baseURL apiClientu už obsahuje /api — voláme bez dvojitého /api.
        const response = await api.get(
          `/student-practices/${studentPracticeId}/history/`,
        );
        if (!cancelled) {
          // B-16 (UC03 AC-02): historie je chronologická — nejstarší nahoře.
          const items = response.data?.results || response.data || [];
          const sorted = (Array.isArray(items) ? [...items] : []).sort((a, b) => {
            const aTime = new Date(a?.action_date).getTime();
            const bTime = new Date(b?.action_date).getTime();
            const aValid = !Number.isNaN(aTime);
            const bValid = !Number.isNaN(bTime);
            if (aValid && bValid) return aTime - bTime;
            if (aValid) return -1;
            if (bValid) return 1;
            return 0;
          });
          setHistory(sorted);
          loadedPracticeId.current = studentPracticeId;
        }
      } catch {
        if (!cancelled) {
          setHistory([]);
          loadedPracticeId.current = studentPracticeId;
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    fetchHistory();
    return () => {
      cancelled = true;
    };
  }, [studentPracticeId, api, refreshKey]);

  if (loading) {
    return (
      <Container property="py-4">
        <Paragraph property="text-gray-500 text-sm">
          {"Načítání historie praxe..."}
        </Paragraph>
      </Container>
    );
  }

  if (!history || history.length === 0) {
    return (
      <Container property="py-4">
        <Paragraph property="text-gray-500 text-sm">
          {"Žádná historie praxe k zobrazení"}
        </Paragraph>
      </Container>
    );
  }

  return (
    <Container property="relative pl-4">
      {/* Vertikální čára */}
      <div className="absolute left-6 top-2 bottom-2 w-0.5 bg-gray-300" />

      <Container property="space-y-6">
        {history.map((item, index) => {
          // Vzestupné pořadí → nejnovější (zvýrazněný) bod je poslední.
          const isLatest = index === history.length - 1;
          return (
            <Container key={index} property="relative flex items-start gap-4">
              {/* Bod na časové ose */}
              <div
                className={`relative z-10 mt-1.5 w-4 h-4 rounded-full border-2 shrink-0 ${
                  isLatest
                    ? "bg-blue-600 border-blue-600"
                    : "bg-white border-gray-400"
                }`}
              />

              {/* Obsah */}
              <Container property="flex-1 min-w-0">
                <Paragraph
                  property={`text-sm font-semibold ${
                    isLatest ? "text-blue-700" : "text-gray-700"
                  }`}
                >
                  {item.action_description}
                </Paragraph>
                <Paragraph property="text-xs text-gray-500 mt-0.5">
                  {formatDate(item.action_date)} •{" "}
                  {item.user_name || item.actor_name || "—"}
                </Paragraph>
              </Container>
            </Container>
          );
        })}
      </Container>
    </Container>
  );
}
