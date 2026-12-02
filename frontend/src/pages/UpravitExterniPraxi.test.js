import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import UpravitExterniPraxi from "./UpravitExterniPraxi";
import { useCodeListAPI } from "@api/code_list/code_listAPI";
import { useNabidkaAPI } from "@api/nabidka/nabidkaAPI";
import { useMessage } from "@hooks/MessageContext";
import { useAresAPI } from "@api/ARES/aresJusticeAPI";

jest.mock("@api/code_list/code_listAPI");
jest.mock("@api/nabidka/nabidkaAPI");
jest.mock("@hooks/MessageContext");
jest.mock("@api/ARES/aresJusticeAPI");
jest.mock("@hooks/useDebounce", () => (value) => value);
jest.mock("@core/Button/BackButton", () => () => <button type="button">Zpět</button>);
jest.mock("@core/Form/TextField", () => ({ id, value, label, onChange, error }) => (
  <div>
    <span>{label}</span>
    <input aria-label={id} value={value || ""} onChange={(e) => onChange({ [id]: e.target.value })} />
    {error && <p>{error}</p>}
  </div>
));
jest.mock("@core/Form/DropDown", () => ({ id, value, label, options = [], onChange, error }) => (
  <div>
    <span>{label}</span>
    <select aria-label={id} value={value || ""} onChange={(e) => onChange({ [id]: e.target.value })}>
      <option value="">-</option>
      {options.map((option) => (
        <option key={option.value} value={option.value}>{option.label}</option>
      ))}
    </select>
    {error && <p>{error}</p>}
  </div>
));
jest.mock("@core/Form/TextBox", () => ({ id, value, label, onChange, error }) => (
  <div>
    <span>{label}</span>
    <textarea aria-label={id} value={value || ""} onChange={(e) => onChange({ [id]: e.target.value })} />
    {error && <p>{error}</p>}
  </div>
));
jest.mock("@core/Form/DatePicker", () => ({ id, value, label, onChange, error }) => (
  <div>
    <span>{label}</span>
    <input aria-label={id} value={value || ""} onChange={(e) => onChange({ [id]: e.target.value })} />
    {error && <p>{error}</p>}
  </div>
));
jest.mock("@core/Container/Container", () => ({ children }) => <div>{children}</div>);
jest.mock("@core/Text/Headings", () => ({ children }) => <h2>{children}</h2>);
jest.mock("@components/core/Text/Paragraph", () => ({ children, ...props }) => <p {...props}>{children}</p>);

const mockGetExternalPractice = jest.fn();
const mockUpdateExternalPractice = jest.fn();
const mockAddMessage = jest.fn();
const mockCalculateEndDate = jest.fn();
const mockAresGetEntity = jest.fn();

const prefill = {
  student_practice_id: 42,
  practice_id: 84,
  workflow_status: "CONTENT_REJECTED",
  workflow_status_label: "Zamítnutí obsahu",
  rejection_reason: "Obsah neodpovídá studijnímu programu.",
  employer_name: "Externí Firma s.r.o.",
  contact_person: "Jan Novák",
  contact_email: "jan@firma.cz",
  ico: "12345678",
  address: "Náměstí 1, Praha",
  contact_phone: "+420123456789",
  subject_id: 8,
  title: "Individuální praxe",
  description: "Popis praxe",
  responsibilities: "Náplň praxe",
  available_positions: 2,
  start_date: "05.01.2027",
  end_date: "01.02.2027",
  coefficient: "1.00",
  external_details_file_name: "detaily_praxe.pdf",
};

beforeEach(() => {
  jest.clearAllMocks();
  useCodeListAPI.mockReturnValue({
    getUniqueSubjects: jest.fn().mockResolvedValue([{ label: "AT-L4-PRAXE - AT praxe 4", value: "8" }]),
  });
  useNabidkaAPI.mockReturnValue({
    getExternalPractice: mockGetExternalPractice,
    updateExternalPractice: mockUpdateExternalPractice,
    calculateEndDate: mockCalculateEndDate,
  });
  useMessage.mockReturnValue({ addMessage: mockAddMessage });
  useAresAPI.mockReturnValue({ getEntityByICO: mockAresGetEntity });
  mockGetExternalPractice.mockResolvedValue(prefill);
  mockUpdateExternalPractice.mockResolvedValue({ practice_id: 84 });
  mockCalculateEndDate.mockResolvedValue("01.02.2027");
  mockAresGetEntity.mockResolvedValue({ found: false });
});

const renderPage = () =>
  render(
    <MemoryRouter initialEntries={["/upravit-externi-praxi/42"]}>
      <Routes>
        <Route path="/upravit-externi-praxi/:id" element={<UpravitExterniPraxi />} />
        <Route path="/karta-praxe/:id" element={<div data-testid="karta-praxe-route" />} />
      </Routes>
    </MemoryRouter>
  );

describe("UpravitExterniPraxi (WP-13)", () => {
  test("načte přihlášku a formulář předvyplní", async () => {
    renderPage();

    expect(await screen.findByText("Upravit individuální praxi")).toBeInTheDocument();
    await waitFor(() => expect(mockGetExternalPractice).toHaveBeenCalledWith("42"));
    expect(screen.getByLabelText("employer_name")).toHaveValue("Externí Firma s.r.o.");
    expect(screen.getByLabelText("title")).toHaveValue("Individuální praxe");
    expect(screen.getByLabelText("subject_id")).toHaveValue("8");
    expect(screen.getByLabelText("coefficient")).toHaveValue("1");
    expect(screen.getByLabelText("start_date")).toHaveValue("05.01.2027");
    expect(screen.getByText(/Aktuální příloha: detaily_praxe.pdf/)).toBeInTheDocument();
    // P3: důvod zamítnutí je vidět i v edit formuláři.
    expect(screen.getByText("Obsah praxe byl zamítnut. Důvod: Obsah neodpovídá studijnímu programu.")).toBeInTheDocument();
  });

  test("P2b: po předvyplnění se nespustí ARES ani přepočet konce praxe", async () => {
    renderPage();

    await screen.findByText("Upravit individuální praxi");
    await waitFor(() => expect(mockGetExternalPractice).toHaveBeenCalled());
    expect(mockAresGetEntity).not.toHaveBeenCalled();
    expect(mockCalculateEndDate).not.toHaveBeenCalled();
  });

  test("P2b: ARES jde v režimu úpravy vyvolat ručním tlačítkem", async () => {
    renderPage();

    await screen.findByText("Upravit individuální praxi");
    fireEvent.click(await screen.findByRole("button", { name: "Vyhledat v registru ARES" }));

    await waitFor(() => expect(mockAresGetEntity).toHaveBeenCalledWith("12345678"));
  });

  test("P2b: změna termínu studentem přepočítá konec praxe", async () => {
    renderPage();

    await screen.findByText("Upravit individuální praxi");
    expect(mockCalculateEndDate).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("start_date"), { target: { value: "10.01.2027" } });

    await waitFor(() => expect(mockCalculateEndDate).toHaveBeenCalledWith("10.01.2027", "1"));
  });

  test("uloží úpravu bez nové přílohy a vrátí studenta na kartu praxe", async () => {
    renderPage();

    const submit = await screen.findByRole("button", { name: "Uložit a odeslat ke schválení" });
    fireEvent.change(screen.getByLabelText("title"), { target: { value: "Upravená praxe" } });
    fireEvent.click(submit);

    await waitFor(() => expect(mockUpdateExternalPractice).toHaveBeenCalledWith("42", expect.objectContaining({
      title: "Upravená praxe",
      employer_name: "Externí Firma s.r.o.",
    })));
    // P1: bez nově vybraného souboru se klíč přílohy vůbec neposílá.
    expect(mockUpdateExternalPractice.mock.calls[0][1]).not.toHaveProperty("external_details_file");
    expect(await screen.findByTestId("karta-praxe-route")).toBeInTheDocument();
    expect(mockAddMessage).toHaveBeenCalledWith("Praxe byla upravena a odeslána ke schválení", "S");
  });

  test("při chybě serveru zobrazí chybovou hlášku a zůstane na formuláři", async () => {
    mockUpdateExternalPractice.mockRejectedValue({
      details: "Individuální praxi lze upravit jen po zamítnutí obsahu.",
      response: { data: { detail: "Individuální praxi lze upravit jen po zamítnutí obsahu." } },
    });
    renderPage();

    const submit = await screen.findByRole("button", { name: "Uložit a odeslat ke schválení" });
    fireEvent.click(submit);

    await waitFor(() => expect(mockAddMessage).toHaveBeenCalledWith(
      expect.stringContaining("Individuální praxi lze upravit jen po zamítnutí obsahu."),
      "E"
    ));
    expect(screen.queryByTestId("karta-praxe-route")).not.toBeInTheDocument();
  });
});
