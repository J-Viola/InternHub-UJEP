import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import ExternalPracticeForm from "./ExternalPracticeForm";
import { useAresAPI } from "@api/ARES/aresJusticeAPI";

jest.mock("@api/ARES/aresJusticeAPI");
jest.mock("@hooks/useApi", () => ({ useApi: () => ({}) }));
jest.mock("@hooks/useDebounce", () => (value) => value);
jest.mock("@core/Form/TextField", () => ({ id, value, label, onChange, disabled }) => (
  <div>
    <span>{label}</span>
    <input aria-label={id} value={value || ""} disabled={disabled} onChange={(e) => onChange({ [id]: e.target.value })} />
  </div>
));
jest.mock("@core/Form/DropDown", () => ({ label, options = [] }) => (
  <div>
    <span>{label}</span>
    {options.map((option) => <span key={option.value}>{option.label}</span>)}
  </div>
));
jest.mock("@core/Form/TextBox", () => ({ label }) => <span>{label}</span>);
jest.mock("@core/Form/DatePicker", () => ({ label }) => <span>{label}</span>);
jest.mock("@core/Container/Container", () => ({ children }) => <div>{children}</div>);
jest.mock("@core/Text/Headings", () => ({ children }) => <h2>{children}</h2>);
jest.mock("@components/core/Text/Paragraph", () => ({ children, ...props }) => <p {...props}>{children}</p>);

const deferred = () => {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
};

describe("ExternalPracticeForm file and ARES race guards", () => {
  const lookup = jest.fn();
  const baseProps = { formData: {}, handleChange: jest.fn(), handleSubmit: jest.fn(), subjects: [] };
  beforeEach(() => { jest.clearAllMocks(); useAresAPI.mockReturnValue({ getEntityByICO: lookup }); });

  test("valid file A then invalid B clears A and blocks submit", () => {
    const fileA = new File(["valid"], "details.pdf", { type: "application/pdf" });
    const handleChange = jest.fn();
    const handleSubmit = jest.fn();
    const { rerender } = render(<ExternalPracticeForm {...baseProps} formData={{ external_details_file: fileA }} handleChange={handleChange} handleSubmit={handleSubmit} />);
    const fileInput = screen.getByLabelText(/Dokument s detaily praxe/);
    const invalidFile = new File(["bad"], "details.exe", { type: "application/octet-stream" });
    fireEvent.change(fileInput, { target: { files: [invalidFile] } });
    expect(handleChange).toHaveBeenCalledWith({ external_details_file: null });
    rerender(<ExternalPracticeForm {...baseProps} formData={{ external_details_file: null }} handleChange={handleChange} handleSubmit={handleSubmit} />);
    fireEvent.click(screen.getByRole("button", { name: "Odeslat ke schválení" }));
    expect(handleSubmit).not.toHaveBeenCalled();
  });

  test("oversized replacement clears the previously selected file", () => {
    const handleChange = jest.fn();
    const priorFile = new File(["ok"], "prior.pdf", { type: "application/pdf" });
    render(<ExternalPracticeForm {...baseProps} formData={{ external_details_file: priorFile }} handleChange={handleChange} />);
    const input = screen.getByLabelText(/Dokument s detaily praxe/);
    const huge = new File(["x"], "huge.pdf", { type: "application/pdf" });
    Object.defineProperty(huge, "size", { value: 11 * 1024 * 1024 });
    fireEvent.change(input, { target: { files: [huge] } });
    expect(handleChange).toHaveBeenCalledWith({ external_details_file: null });
  });

  test("slow old ICO response cannot overwrite newer response", async () => {
    const first = deferred();
    const second = deferred();
    lookup.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    const handleChange = jest.fn();
    const { rerender } = render(<ExternalPracticeForm {...baseProps} formData={{ ico: "11111111" }} handleChange={handleChange} />);
    rerender(<ExternalPracticeForm {...baseProps} formData={{ ico: "22222222" }} handleChange={handleChange} />);
    second.resolve({ obchodniJmeno: "Novější firma", sidlo: { textovaAdresa: "Nová adresa" } });
    await waitFor(() => expect(handleChange).toHaveBeenCalledWith(expect.objectContaining({ employer_name: "Novější firma" })));
    first.resolve({ obchodniJmeno: "Stará firma", sidlo: { textovaAdresa: "Stará adresa" } });
    await Promise.resolve();
    expect(handleChange).not.toHaveBeenCalledWith(expect.objectContaining({ employer_name: "Stará firma" }));
  });

  test.each([404, 503])("ARES %s clears any previous prefills", async (status) => {
    lookup.mockRejectedValue({ response: { status } });
    const handleChange = jest.fn();
    render(<ExternalPracticeForm {...baseProps} formData={{ ico: "12345678", employer_name: "Stará firma", address: "Stará adresa" }} handleChange={handleChange} />);
    await waitFor(() => expect(handleChange).toHaveBeenCalledWith({ employer_name: "", address: "", ares_locked: false }));
  });
});

describe("ExternalPracticeForm podle BDD UC02", () => {
  const lookup = jest.fn();
  const baseProps = { formData: {}, handleChange: jest.fn(), handleSubmit: jest.fn(), subjects: [] };
  beforeEach(() => { jest.clearAllMocks(); useAresAPI.mockReturnValue({ getEntityByICO: lookup }); });

  test("formulář má noValidate (bez anglické nativní hlášky)", () => {
    const { container } = render(<ExternalPracticeForm {...baseProps} />);
    // eslint-disable-next-line testing-library/no-container, testing-library/no-node-access
    const form = container.querySelector("form");
    expect(form).not.toBeNull();
    expect(form.noValidate).toBe(true);
  });

  test("příloha přijímá jen PDF a jiný formát hlásí česky", () => {
    const handleChange = jest.fn();
    render(<ExternalPracticeForm {...baseProps} handleChange={handleChange} />);
    const input = screen.getByLabelText(/Dokument s detaily praxe/);
    expect(input).toHaveAttribute("accept", ".pdf");

    const docx = new File(["doc"], "detaily.docx", { type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document" });
    fireEvent.change(input, { target: { files: [docx] } });
    expect(handleChange).toHaveBeenCalledWith({ external_details_file: null });
    expect(screen.getByText("Povolený formát přílohy je pouze PDF.")).toBeInTheDocument();
  });

  test("tlačítko Vyhledat v registru ARES spustí lookup podle IČO", async () => {
    lookup.mockResolvedValue({ obchodniJmeno: "Univerzita", sidlo: { textovaAdresa: "Pasteurova 1" } });
    render(<ExternalPracticeForm {...baseProps} formData={{ ico: "44555601" }} />);
    await waitFor(() => expect(lookup).toHaveBeenCalledWith("44555601"));
    expect(await screen.findByText("Údaje firmy načteny z ARES")).toBeInTheDocument();

    lookup.mockClear();
    fireEvent.click(screen.getByRole("button", { name: "Vyhledat v registru ARES" }));
    await waitFor(() => expect(lookup).toHaveBeenCalledWith("44555601"));
  });

  test("po nálezu ARES se Název organizace a Sídlo uzamknou", async () => {
    lookup.mockResolvedValue({ obchodniJmeno: "Univerzita", sidlo: { textovaAdresa: "Pasteurova 1" } });
    render(<ExternalPracticeForm {...baseProps} formData={{ ico: "44555601" }} />);
    expect(await screen.findByText("Údaje firmy načteny z ARES")).toBeInTheDocument();
    expect(screen.getByLabelText("employer_name")).toBeDisabled();
    expect(screen.getByLabelText("address")).toBeDisabled();
  });

  test("nenalezené IČO nechá název organizace prázdný a odemčený", async () => {
    lookup.mockResolvedValue({ found: false });
    const handleChange = jest.fn();
    render(<ExternalPracticeForm {...baseProps} formData={{ ico: "00000000", employer_name: "Stará firma", address: "Stará adresa" }} handleChange={handleChange} />);
    await waitFor(() => expect(handleChange).toHaveBeenCalledWith({ employer_name: "", address: "", ares_locked: false }));
    expect(await screen.findByText("Subjekt s tímto IČO nebyl v registru ARES nalezen")).toBeInTheDocument();
    expect(screen.getByLabelText("employer_name")).toBeEnabled();
    expect(screen.getByLabelText("address")).toBeEnabled();
  });

  test("popisky a tlačítka odpovídají BDD UC02", () => {
    render(<ExternalPracticeForm {...baseProps} />);
    [
      "Název organizace",
      "Kontaktní osoba",
      "Sídlo",
      "Rozsah hodin",
      "Termín od",
      "Termín do",
      "Popis stáže",
      "Popis náplně",
    ].forEach((label) => {
      expect(screen.getByText(label)).toBeInTheDocument();
    });
    expect(screen.queryByText("Adresa")).not.toBeInTheDocument();
    expect(screen.queryByText("Náplň práce")).not.toBeInTheDocument();
    expect(screen.queryByText("Vytvořit praxi")).not.toBeInTheDocument();
    expect(screen.getByText("0,5 úvazku (4 h denně)")).toBeInTheDocument();
    expect(screen.getByText("1 úvazek (8 h denně)")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Odeslat ke schválení" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Vyhledat v registru ARES" })).toBeInTheDocument();
  });
});
