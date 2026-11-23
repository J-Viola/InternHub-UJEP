import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import VytvoritExterniPraxi from "./VytvoritExterniPraxi";
import { useCodeListAPI } from "@api/code_list/code_listAPI";
import { useNabidkaAPI } from "@api/nabidka/nabidkaAPI";
import { useMessage } from "@hooks/MessageContext";
import { useUser } from "@hooks/UserProvider";
import { useAresAPI } from "@api/ARES/aresJusticeAPI";
import User from "@auth/UserObj";

jest.mock("@api/code_list/code_listAPI");
jest.mock("@api/nabidka/nabidkaAPI");
jest.mock("@hooks/MessageContext");
jest.mock("@hooks/UserProvider");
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

const mockNavigate = jest.fn();
jest.mock("react-router-dom", () => ({
  ...jest.requireActual("react-router-dom"),
  useNavigate: () => mockNavigate,
}));

const mockCreateExternalPractice = jest.fn();
const mockAddMessage = jest.fn();

const userWithRole = (role) => {
  const user = new User();
  user.setUser({ role, user_id: 1, username: "at4", email: "at4@test.local" });
  return user;
};

beforeEach(() => {
  jest.clearAllMocks();
  useCodeListAPI.mockReturnValue({
    getUniqueSubjects: jest.fn().mockResolvedValue([{ label: "AT-L4-PRAXE - AT praxe 4", value: "8" }]),
  });
  useNabidkaAPI.mockReturnValue({
    createExternalPractice: mockCreateExternalPractice,
    calculateEndDate: jest.fn().mockResolvedValue("2027-02-01"),
  });
  useMessage.mockReturnValue({ addMessage: mockAddMessage });
  useUser.mockReturnValue({ user: userWithRole("ST") });
  useAresAPI.mockReturnValue({ getEntityByICO: jest.fn() });
});

const fillRequiredFields = () => {
  fireEvent.change(screen.getByLabelText("employer_name"), { target: { value: "AT Firma 4 s.r.o." } });
  fireEvent.change(screen.getByLabelText("subject_id"), { target: { value: "8" } });
  fireEvent.change(screen.getByLabelText("coefficient"), { target: { value: "1" } });
  fireEvent.change(screen.getByLabelText("available_positions"), { target: { value: "1" } });
  fireEvent.change(screen.getByLabelText("title"), { target: { value: "AT L4 Individuální praxe student2" } });
  fireEvent.change(screen.getByLabelText("start_date"), { target: { value: "2027-01-05" } });
  fireEvent.change(screen.getByLabelText("end_date"), { target: { value: "2027-02-01" } });
};

describe("VytvoritExterniPraxi (individuální praxe)", () => {
  test("nadpis formuláře je Zadat individuální praxi", async () => {
    render(<VytvoritExterniPraxi />);
    expect(await screen.findByText("Zadat individuální praxi")).toBeInTheDocument();
    expect(screen.queryByText("Vytvořit mimosystémovou praxi")).not.toBeInTheDocument();
  });

  test("bez přílohy zobrazí českou hlášku a nic neodešle", async () => {
    render(<VytvoritExterniPraxi />);
    const submit = await screen.findByRole("button", { name: "Odeslat ke schválení" });
    fillRequiredFields();
    fireEvent.click(submit);

    expect(await screen.findByText("Nahrání dokumentu s detaily praxe je povinné")).toBeInTheDocument();
    expect(mockCreateExternalPractice).not.toHaveBeenCalled();
    expect(mockAddMessage).toHaveBeenCalledWith("Zkontrolujte prosím chyby ve formuláři.", "W");
  });

  test("po úspěšném vytvoření přesměruje studenta na /praxe a nechá toast", async () => {
    mockCreateExternalPractice.mockResolvedValue({ practice_id: 1 });
    render(<VytvoritExterniPraxi />);
    const submit = await screen.findByRole("button", { name: "Odeslat ke schválení" });
    fillRequiredFields();
    const file = new File(["pdf"], "detaily_praxe.pdf", { type: "application/pdf" });
    fireEvent.change(screen.getByLabelText(/Dokument s detaily praxe/), { target: { files: [file] } });
    fireEvent.click(submit);

    await waitFor(() => expect(mockCreateExternalPractice).toHaveBeenCalled());
    await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith("/praxe"));
    expect(mockAddMessage).toHaveBeenCalledWith("Mimosystémová praxe byla úspěšně vytvořena.", "S");
    expect(mockNavigate).not.toHaveBeenCalledWith("/nabidka");
  });

  test("po úspěchu přesměruje ne-studenta (VY) na /nabidka", async () => {
    useUser.mockReturnValue({ user: userWithRole("VY") });
    mockCreateExternalPractice.mockResolvedValue({ practice_id: 2 });
    render(<VytvoritExterniPraxi />);
    const submit = await screen.findByRole("button", { name: "Odeslat ke schválení" });
    fillRequiredFields();
    const file = new File(["pdf"], "detaily_praxe.pdf", { type: "application/pdf" });
    fireEvent.change(screen.getByLabelText(/Dokument s detaily praxe/), { target: { files: [file] } });
    fireEvent.click(submit);

    await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith("/nabidka"));
    expect(mockNavigate).not.toHaveBeenCalledWith("/praxe");
  });
});
