import React, { useState, useEffect, useRef } from "react";
import { useNavigate, useParams } from "react-router-dom";
import Container from "@core/Container/Container";
import BackButton from "@core/Button/BackButton";
import Headings from "@core/Text/Headings";
import Paragraph from "@components/core/Text/Paragraph";
import ExternalPracticeForm from "@components/Forms/ExternalPracticeForm";
import { useCodeListAPI } from "@api/code_list/code_listAPI";
import { useNabidkaAPI } from "@api/nabidka/nabidkaAPI";
import { useMessage } from "@hooks/MessageContext";
import { validateRequired } from "@utils/validationUtils";
import LoadingState from "@components/core/Feedback/LoadingState";
import ErrorState from "@components/core/Feedback/ErrorState";
import getApiErrorMessage from "@utils/apiErrorUtils";

const asOptionValue = (value) => (value === null || value === undefined ? "" : String(value));

// DropDown „Rozsah hodin“ zná jen 0,5 a 1 úvazku.
const asCoefficientOption = (value) => {
    const parsed = Number(value);
    if (!Number.isFinite(parsed)) return "";
    if (parsed === 1) return "1";
    if (parsed === 0.5) return "0.5";
    return "";
};

// Příloha se posílá jen tehdy, když ji student skutečně vybere — jinak by
// prázdný klíč mohl na backendu smazat uložený soubor (P1).
const toFormData = (data) => ({
    employer_name: data.employer_name || "",
    contact_person: data.contact_person || "",
    contact_email: data.contact_email || "",
    ico: data.ico || "",
    address: data.address || "",
    contact_phone: data.contact_phone || "",
    subject_id: asOptionValue(data.subject_id),
    title: data.title || "",
    description: data.description || "",
    responsibilities: data.responsibilities || "",
    available_positions: asOptionValue(data.available_positions),
    start_date: data.start_date || "",
    end_date: data.end_date || "",
    coefficient: asCoefficientOption(data.coefficient),
});

export default function UpravitExterniPraxi() {
    const { id } = useParams();
    const [formData, setFormData] = useState({});
    const [existingFileName, setExistingFileName] = useState("");
    const [rejectionReason, setRejectionReason] = useState("");
    const [subjects, setSubjects] = useState([]);
    const [errors, setErrors] = useState({});
    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState(false);
    const scheduleChangedByUser = useRef(false);
    const codeList = useCodeListAPI();
    const nabidkaAPI = useNabidkaAPI();
    const navigate = useNavigate();
    const { addMessage } = useMessage();

    const fetchInitData = async () => {
        setLoading(true);
        setLoadError(false);
        try {
            const [practice, subjectOptions] = await Promise.all([
                nabidkaAPI.getExternalPractice(id),
                codeList.getUniqueSubjects(),
            ]);
            scheduleChangedByUser.current = false;
            setFormData(toFormData(practice || {}));
            setExistingFileName(practice?.external_details_file_name || "");
            setRejectionReason(practice?.rejection_reason || "");
            setSubjects(subjectOptions);
        } catch (error) {
            addMessage(getApiErrorMessage(error, "Chyba při načítání individuální praxe"), "E");
            setLoadError(true);
        } finally {
            setLoading(false);
        }
    };

    useEffect(() => {
        if (id) {
            fetchInitData();
        }
    }, [id]);

    // Stejné dopočítání konce praxe jako při vytvoření.
    const handleCalc = async (startDate, coefficient) => {
        if (startDate && coefficient) {
            const endDate = await nabidkaAPI.calculateEndDate(startDate, coefficient);
            if (endDate) {
                setFormData((prev) => ({
                    ...prev,
                    end_date: endDate,
                }));
            }
        }
    };

    // P2b: přepočet jen když student skutečně změní termín/úvazek — ne po
    // předvyplnění z uložené praxe (jinak by se přepsal uložený end_date).
    useEffect(() => {
        if (!scheduleChangedByUser.current) return;
        if (formData.coefficient && formData.start_date) {
            handleCalc(formData.start_date, formData.coefficient);
        }
    }, [formData.coefficient, formData.start_date]);

    const validateForm = () => {
        const newErrors = {};
        const required = ["employer_name", "subject_id", "title", "start_date", "end_date", "coefficient", "available_positions"];

        required.forEach((field) => {
            if (!validateRequired(formData[field])) {
                newErrors[field] = "Toto pole je povinné.";
            }
        });

        // Příloha je při úpravě volitelná — mění se jen tehdy, když ji student nahraje.
        if (!formData.external_details_file && !existingFileName) {
            newErrors.external_details_file = "Nahrání dokumentu s detaily praxe je povinné";
        }

        setErrors(newErrors);
        return Object.keys(newErrors).length === 0;
    };

    const handleSave = async () => {
        if (!validateForm()) {
            addMessage("Zkontrolujte prosím chyby ve formuláři.", "W");
            return;
        }

        setErrors({});
        try {
            const res = await nabidkaAPI.updateExternalPractice(id, formData);
            if (res) {
                addMessage("Praxe byla upravena a odeslána ke schválení", "S");
                navigate(`/karta-praxe/${id}`);
            }
        } catch (error) {
            console.error("Chyba při úpravě mimosystémové praxe:", error);
            // Pole formuláře se plní, jen když server vrátil mapu polí (ne obecný detail).
            const data = error.response?.data;
            if (data && typeof data === "object" && !data.detail) {
                setErrors(data);
            }
            addMessage(getApiErrorMessage(error, "Došlo k chybě při úpravě mimosystémové praxe."), "E");
        }
    };

    const handleChange = (inputObj) => {
        // P2b: přepočet konce praxe jen po skutečné změně termínu/úvazku.
        if (inputObj && ("start_date" in inputObj || "coefficient" in inputObj)) {
            scheduleChangedByUser.current = true;
        }
        setFormData((prev) => ({
            ...prev,
            ...inputObj,
        }));
    };

    return (
        <div className="page-container" style={{ maxWidth: "800px", margin: "0 auto" }}>
            <BackButton />
            {loading && <LoadingState message={"Načítání formuláře..."} />}
            {!loading && loadError && (
                <ErrorState description={"Chybu individuální praxe se nepodařilo načíst"} onRetry={fetchInitData} />
            )}
            {!loading && !loadError && (
                <Container property="bg-white mt-2 p-8 rounded-lg shadow-sm">
                    <Headings sizeTag="h2" property="text-2xl font-bold mb-6">
                        {"Upravit individuální praxi"}
                    </Headings>
                    {rejectionReason && (
                        <Container property="bg-red-50 border-l-4 border-red-400 p-4 rounded-r-lg shadow-sm mb-4">
                            <Paragraph property="text-red-800 font-medium">
                                {`Obsah praxe byl zamítnut. Důvod: ${rejectionReason}`}
                            </Paragraph>
                        </Container>
                    )}
                    <ExternalPracticeForm
                        formData={formData}
                        handleChange={handleChange}
                        handleSubmit={handleSave}
                        errors={errors}
                        subjects={subjects}
                        isEdit={true}
                        existingFileName={existingFileName}
                    />
                </Container>
            )}
        </div>
    );
}
