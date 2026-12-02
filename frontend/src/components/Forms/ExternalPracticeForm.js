import React, { useEffect, useRef, useState } from "react";
import Container from "@core/Container/Container";
import TextField from "@core/Form/TextField";
import DropDown from "@core/Form/DropDown";
import TextBox from "@core/Form/TextBox";
import CustomDatePicker from "@core/Form/DatePicker";
import Headings from "@core/Text/Headings";
import Paragraph from "@components/core/Text/Paragraph";
import { useAresAPI } from "@api/ARES/aresJusticeAPI";
import useDebounce from "@hooks/useDebounce";

// Shodné se settings.MAX_UPLOAD_SIZE (10 MB) na backendu.
const MAX_EXTERNAL_DETAILS_SIZE = 10 * 1024 * 1024;

export default function ExternalPracticeForm({
  formData,
  handleChange,
  handleSubmit,
  errors = {},
  subjects = [],
  isEdit = false,
  existingFileName = "",
}) {
  const aresAPI = useAresAPI();
  const [aresLoading, setAresLoading] = useState(false);
  const [aresStatus, setAresStatus] = useState(null); // { type: 'success'|'warning'|'error', text: '' }
  const [aresLocked, setAresLocked] = useState(false);
  const [detailsFileError, setDetailsFileError] = useState("");
  const aresSequence = useRef(0);

  const debouncedIco = useDebounce(formData?.ico, 500);

  const runAresLookup = async (icoValue) => {
    const sequence = ++aresSequence.current;
    setAresLoading(true);
    setAresStatus(null);
    // Během lookupu jsou pole odemčená; zamknou se až po úspěšném prefillu.
    setAresLocked(false);
    try {
      const data = await aresAPI.getEntityByICO(icoValue);
      if (sequence !== aresSequence.current) return;
      if (data && (data.obchodniJmeno || data.name)) {
        const companyName = data.obchodniJmeno || data.name;
        const address = data.sidlo?.textovaAdresa || data.address || "";
        handleChange({
          employer_name: companyName,
          address: address,
          ares_locked: true,
        });
        setAresLocked(true);
        setAresStatus({
          type: "success",
          text: data.source === "cache"
            ? "Údaje firmy načteny z databáze (cache)"
            : "Údaje firmy načteny z ARES",
        });
      } else if (data && data.found === false) {
        handleChange({ employer_name: "", address: "", ares_locked: false });
        setAresStatus({ type: "warning", text: "Subjekt s tímto IČO nebyl v registru ARES nalezen" });
      }
    } catch (err) {
      if (sequence !== aresSequence.current) return;
      handleChange({ employer_name: "", address: "", ares_locked: false });
      const code = err.code || err.response?.data?.error_code;
      if (code === "ARES_NOT_FOUND") {
        // 404 → subjekt nenalezen v ARES, pole odemčená.
        setAresStatus({ type: "warning", text: "Subjekt s tímto IČO nebyl v registru ARES nalezen" });
      } else if (
        code === "ARES_UNAVAILABLE" ||
        err.response?.status === 503 ||
        (err.response?.status === 404 && err.response?.data?.manual_input)
      ) {
        // 503 → výpadek ARES + cache miss → manuální režim.
        setAresStatus({ type: "warning", text: "ARES je nedostupný. Vyplňte údaje ručně." });
      } else {
        setAresStatus({ type: "warning", text: "Nepodařilo se ověřit IČO v ARES. Zkontrolujte IČO." });
      }
    } finally {
      if (sequence === aresSequence.current) setAresLoading(false);
    }
  };

  useEffect(() => {
    // P2b: v režimu úpravy se ARES automaticky nedotazuje — předvyplněné IČO
    // by jinak hned po načtení přepsalo uložené údaje. Zůstává jen ruční
    // tlačítko „Vyhledat v registru ARES“.
    if (isEdit) return;

    const ico = String(debouncedIco ?? "").trim();
    if (ico.length !== 8) {
      setAresStatus(null);
      setAresLocked(false);
      return;
    }

    // Lookup se řídí jen IČO; useCallback by kvůli nestabilnímu handleChange z rodiče
    // spouštěl efekt donekonečna.
    runAresLookup(ico);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debouncedIco]);

  const handleFileChange = (e) => {
    const file = e.target.files[0];
    setDetailsFileError("");
    if (!file) {
      handleChange({ external_details_file: null });
      return;
    }
    const isAllowed = /\.pdf$/i.test(file.name);
    if (!isAllowed) {
      handleChange({ external_details_file: null });
      setDetailsFileError("Povolený formát přílohy je pouze PDF.");
      e.target.value = "";
      return;
    }
    if (file.size > MAX_EXTERNAL_DETAILS_SIZE) {
      handleChange({ external_details_file: null });
      setDetailsFileError("Nahrávaný soubor je příliš velký.");
      e.target.value = "";
      return;
    }
    handleChange({ external_details_file: file });
  };

  const handleIcoChange = (value) => {
    aresSequence.current += 1;
    handleChange(value);
  };

  const handleAresSearch = () => {
    const ico = String(formData?.ico ?? "").trim();
    if (ico.length !== 8) return;
    runAresLookup(ico);
  };

  const coefficientOptions = [
    { label: "0,5 úvazku (4 h denně)", value: "0.5" },
    { label: "1 úvazek (8 h denně)", value: "1" },
  ];

  const availablePositions = [
    { label: 1, value: "1" },
    { label: 2, value: "2" },
    { label: 3, value: "3" },
    { label: 4, value: "4" },
    { label: 5, value: "5" },
    { label: 6, value: "6" },
    { label: 7, value: "7" },
    { label: 8, value: "8" },
    { label: 9, value: "9" },
    { label: 10, value: "10" },
  ];

  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        if (!detailsFileError) handleSubmit();
      }}
    >
      {/* Section 1: External Organization */}
      <Headings sizeTag="h4" property="mb-4 font-bold">
        {"Externí organizace"}
      </Headings>

      <Container property="grid gap-2 grid-cols-2 mt-4">
        <div>
          <TextField
            id="employer_name"
            value={formData?.employer_name}
            required={true}
            label={"Název organizace"}
            placeholder={"Název firmy / organizace"}
            onChange={handleChange}
            error={errors.employer_name}
            disabled={aresLocked}
          />
          {aresLocked && (
            <p className="text-xs text-gray-500 mt-1" title={"Údaje jsou uzamčeny z registru ARES"}>
              {"Údaje jsou uzamčeny z registru ARES"}
            </p>
          )}
        </div>

        <TextField
          id="contact_person"
          value={formData?.contact_person}
          label={"Kontaktní osoba"}
          placeholder={"Jméno kontaktní osoby"}
          onChange={handleChange}
          error={errors.contact_person}
        />

        <TextField
          id="contact_email"
          value={formData?.contact_email}
          label={"Kontaktní email"}
          placeholder={"Email kontaktní osoby"}
          type="email"
          onChange={handleChange}
          error={errors.contact_email}
        />

        <TextField
          id="contact_phone"
          value={formData?.contact_phone}
          label={"Kontaktní telefon"}
          placeholder={"Telefonní číslo"}
          onChange={handleChange}
          error={errors.contact_phone}
        />

        <div>
          <TextField
            id="ico"
            value={formData?.ico}
            label={"IČO"}
            placeholder={"Identifikační číslo (nepovinné)"}
            onChange={handleIcoChange}
            error={errors.ico}
          />
          <button
            type="button"
            onClick={handleAresSearch}
            disabled={String(formData?.ico ?? "").trim().length !== 8 || aresLoading}
            className="mt-1 text-sm font-semibold text-facultyCol hover:underline disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {"Vyhledat v registru ARES"}
          </button>
          {aresLoading && (
            <p className="text-xs text-blue-600 mt-1">{"Ověřuji IČO v ARES..."}</p>
          )}
          {aresStatus && (
            <p
              className={`text-xs mt-1 font-medium ${
                aresStatus.type === "success"
                  ? "text-green-600"
                  : "text-amber-600"
              }`}
            >
              {aresStatus.text}
            </p>
          )}
        </div>

        <TextField
          id="address"
          value={formData?.address}
          label={"Sídlo"}
          placeholder={"Sídlo organizace (nepovinné)"}
          onChange={handleChange}
          error={errors.address}
          disabled={aresLocked}
        />
      </Container>

      {/* Section 2: Practice Details */}
      <Headings sizeTag="h4" property="mb-4 mt-6 font-bold">
        {"Údaje praxe"}
      </Headings>

      <Container property="grid gap-2 grid-cols-2 mt-4">
        <DropDown
          id="subject_id"
          value={formData?.subject_id}
          required={true}
          label={"Přiřazený předmět"}
          icon="book"
          options={subjects}
          onChange={handleChange}
          error={errors.subject_id}
        />

        <DropDown
          id="coefficient"
          value={formData?.coefficient}
          required={true}
          label={"Rozsah hodin"}
          options={coefficientOptions}
          onChange={handleChange}
          error={errors.coefficient}
        />

        <CustomDatePicker
          id="start_date"
          value={formData?.start_date}
          label={"Termín od"}
          required={true}
          onChange={handleChange}
          error={errors.start_date}
        />

        <CustomDatePicker
          id="end_date"
          locked={true}
          value={formData?.end_date}
          label={"Termín do"}
          required={true}
          onChange={handleChange}
          error={errors.end_date}
        />

        <DropDown
          id="available_positions"
          value={formData?.available_positions}
          required={true}
          label={"Počet volných míst"}
          icon="users"
          options={availablePositions}
          onChange={handleChange}
          error={errors.available_positions}
        />
      </Container>

      <Container property="w-full gap-2 mt-2 flex-cols">
        <TextField
          id="title"
          value={formData?.title}
          required={true}
          label={"Název"}
          placeholder={"Název stáže"}
          onChange={handleChange}
          error={errors.title}
        />

        <TextBox
          id="description"
          value={formData?.description}
          label={"Popis stáže"}
          placeholder={"Napište popis stáže"}
          onChange={handleChange}
          error={errors.description}
        />

        <TextBox
          id="responsibilities"
          value={formData?.responsibilities}
          label={"Popis náplně"}
          placeholder={"Popište náplň praxe"}
          onChange={handleChange}
          error={errors.responsibilities}
        />
      </Container>

      {/* Povinný dokument s detaily praxe */}
      <Container property="w-full gap-2 mt-4">
        <div>
          <label htmlFor="external_details_file" className="block text-base font-medium text-gray-700 mb-1">
            {"Dokument s detaily praxe"}
            {!isEdit && <span className="text-red-600 ml-1">*</span>}
          </label>
          <input
            type="file"
            id="external_details_file"
            accept=".pdf"
            onChange={handleFileChange}
            aria-required={!isEdit}
            className="block w-full text-sm text-gray-700 file:mr-4 file:py-2 file:px-4 file:rounded-lg file:border-0 file:text-sm file:font-semibold file:bg-blue-50 file:text-blue-700 hover:file:bg-blue-100"
          />
          {isEdit && (
            <Paragraph property="text-xs text-gray-500 mt-1">
              {existingFileName
                ? `Aktuální příloha: ${existingFileName}. Nový soubor nahrajte jen v případě změny.`
                : "Ponechte prázdné, pokud přílohu neměníte."}
            </Paragraph>
          )}
          {(detailsFileError || errors.external_details_file) && (
            <Paragraph property="text-red-500 text-sm mt-1" role="alert">
              {detailsFileError || errors.external_details_file}
            </Paragraph>
          )}
          {formData?.external_details_file?.name && (
            <Paragraph property="text-green-700 text-sm mt-1">
              {"Vybrán soubor"}: {formData.external_details_file.name}
            </Paragraph>
          )}
        </div>
      </Container>

      {/* Submit button */}
      <Container property="flex w-full justify-end ml-auto mt-6">
        <button
          type="submit"
          className="bg-facultyCol text-white px-4 py-2 rounded-lg transition-colors duration-200 mt-2 px-16 cursor-pointer"
        >
          {isEdit ? "Uložit a odeslat ke schválení" : "Odeslat ke schválení"}
        </button>
      </Container>
    </form>
  );
}
