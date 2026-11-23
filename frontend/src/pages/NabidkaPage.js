import React, { useEffect, useState, useCallback, useRef } from "react";
import Container from "@core/Container/Container";
import Headings from "@core/Text/Headings";
import Paragraph from "@components/core/Text/Paragraph";
import NabidkaEntity from "@components/Nabidka/NabidkaEntity";
import FilterNabidka from "@components/Nabidka/FilterNabidka";
import { makeQuery, useCurrentUrl, useSetParams, useFullUrl, useStripParams } from "@hooks/SearchParams";
import { useNabidkaAPI } from "@api/nabidka/nabidkaAPI";
import { useCodeListAPI } from "@api/code_list/code_listAPI";
import Pagination from "@components/core/Pagination";
import useDebounce from "@hooks/useDebounce";
import { useUser } from "@hooks/UserProvider";
import EmptyState from "@core/Feedback/EmptyState";


const PAGE_SIZE = 10;

export default function NabidkaPage() {
    const currentUrl = useCurrentUrl();
    const setParams = useSetParams();
    const fullUrl = useFullUrl();
    const stripUrlParams = useStripParams();
    // A-L1-03: filtry z URL načteme už při prvním renderu, aby je měl
    // k dispozici i debounce efekt a nevznikl fetch bez filtrů.
    const [filterValue, setFilterValue] = useState(() => {
        const urlParams = stripUrlParams(fullUrl);
        return (urlParams && Object.keys(urlParams).length > 0) ? urlParams : {};
    });
    const [data, setData] = useState([]);
    const [count, setCount] = useState(0);
    const [currentPage, setCurrentPage] = useState(1);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState(null);

    const [uniqueLocations, setLocations] = useState([]);
    const [uniqueSubjects, setSubjects] = useState([]);

    const nabidkaAPI = useNabidkaAPI();
    const codelist = useCodeListAPI();
    const { user } = useUser();

    const totalPages = Math.ceil(count / PAGE_SIZE);

    // A-L1-05/R-05: každá změna filtru (i titulku) spustí načtení po debounce.
    const debouncedFilters = useDebounce(filterValue, 400);
    const skipFirstDebounceRun = useRef(true);
    // P2-1: ochrana proti závodu odpovědí — vyhrává poslední vyžádaný fetch.
    const requestIdRef = useRef(0);

    const fetchData = useCallback(async (filters = filterValue, page = currentPage) => {
        const requestId = requestIdRef.current + 1;
        requestIdRef.current = requestId;
        setLoading(true);
        setError(null);
        try {
            const result = await nabidkaAPI.getNabidky({ ...filters, page, page_size: PAGE_SIZE });
            if (requestId !== requestIdRef.current) return; // starší odpověď se zahazuje
            setData(result.results);
            setCount(result.count);
        } catch {
            if (requestId !== requestIdRef.current) return;
            setError("Něco se pokazilo");
        } finally {
            if (requestId === requestIdRef.current) setLoading(false);
        }
    }, []);

    const initFilterOptions = async () => {
        try {
            const [locations, subjects] = await Promise.all([
                codelist.getUniqueLocations(),
                codelist.getUniqueSubjects(),
            ]);
            setLocations(locations);
            setSubjects(subjects);
        } catch {
            // filter options are non-critical, silently ignore
        }
    };

    useEffect(() => {
        // Mount: jediný fetch s filtry z URL (A-L1-03), teprve pak init voleb.
        fetchData(filterValue, 1);
        initFilterOptions();
    }, []);

    const handleFilterChange = (e, id, value, directValue = false) => {
        setFilterValue(prev => {
            const newValue = directValue ? value : e.target.value;
            const key = directValue ? id : e.target.id;
            const updated = { ...prev };
            if (newValue === "" || newValue == null) {
                delete updated[key];
            } else {
                updated[key] = newValue;
            }
            return updated;
        });
    };

    const handleSearchClear = (id) => {
        setFilterValue(prev => {
            const updated = { ...prev };
            delete updated[id];
            return updated;
        });
    };

    const handleClearAll = () => {
        // P2-1: fetch necháváme jen na debounce efektu (jediná cesta).
        setFilterValue({});
        setCurrentPage(1);
        setParams(currentUrl, "");
    };

    const hasActiveFilters = Object.keys(filterValue).length > 0;

    // A-L1-05/R-05: změna kteréhokoli filtru načte výsledky bez „Hledat".
    // První běh přeskočíme — mount už fetchnul s filtry z URL (A-L1-03).
    useEffect(() => {
        if (skipFirstDebounceRun.current) {
            skipFirstDebounceRun.current = false;
            return;
        }
        setCurrentPage(1);
        fetchData(filterValue, 1);
    }, [debouncedFilters]);

    const handleSearchSubmit = () => {
        const queryString = makeQuery(filterValue);
        setParams(currentUrl, queryString);
        setCurrentPage(1);
        fetchData(filterValue, 1);
    };

    const handlePageChange = (page) => {
        setCurrentPage(page);
        fetchData(filterValue, page);
        window.scrollTo({ top: 0, behavior: 'smooth' });
    };

    const isShowingFavorites = filterValue.favorites === "true";
    const handleFavoritesToggle = () => {
        const newFilters = { ...filterValue };
        if (isShowingFavorites) {
            delete newFilters.favorites;
        } else {
            newFilters.favorites = "true";
        }
        // P2-1: fetch necháváme jen na debounce efektu (jediná cesta).
        setFilterValue(newFilters);
        setCurrentPage(1);
    };

    return (
        <>
            <Container property={"flex items-center justify-between mb-4 mt-4"}>
                <Headings sizeTag={"h3"}>{"Nabídka praxí"}</Headings>
            </Container>

            <FilterNabidka
                filterValue={filterValue}
                handleFilterChange={handleFilterChange}
                onSearchClear={handleSearchClear}
                onSearchSubmit={handleSearchSubmit}
                onClearAll={handleClearAll}
                hasActiveFilters={hasActiveFilters}
                locations={uniqueLocations}
                subjects={uniqueSubjects}
            />

            {user?.isStudent() && (
                <Container property="flex justify-end mb-4 -mt-4">
                    <button
                        onClick={handleFavoritesToggle}
                        className={`flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-full border transition-colors duration-200 ${
                            isShowingFavorites
                                ? "bg-red-50 border-red-300 text-red-600"
                                : "bg-white border-gray-300 text-gray-500 hover:border-red-300 hover:text-red-500"
                        }`}
                    >
                        <span>{isShowingFavorites ? "♥" : "♡"}</span>
                        {isShowingFavorites ? "Zobrazuji oblíbené" : "Pouze oblíbené"}
                    </button>
                </Container>
            )}

            {loading && (
                <Container property="flex justify-center py-12">
                    <Paragraph property="text-gray-500">{"Načítání nabídek..."}</Paragraph>
                </Container>
            )}

            {!loading && error && (
                <Container property="flex justify-center py-12">
                    <Paragraph property="text-red-500">{error}</Paragraph>
                </Container>
            )}

            {!loading && !error && data.length === 0 && (
                <EmptyState
                    title={"Žádné nabídky neodpovídají zadaným filtrům"}
                    description={"Zkuste upravit filtry nebo vyhledávací dotaz."}
                    icon="search"
                />
            )}

            {!loading && !error && data.length > 0 && (
                <>
                    <Container property="grid grid-cols-1 gap-4 mt-2">
                        {data.map((entity, index) => (
                            <NabidkaEntity key={entity.practice_id || index} entity={entity} />
                        ))}
                    </Container>

                    <Pagination
                        currentPage={currentPage}
                        totalPages={totalPages}
                        onPageChange={handlePageChange}
                    />
                </>
            )}
        </>
    );
}
