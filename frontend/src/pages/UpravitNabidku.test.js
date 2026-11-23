import React from "react";
import { render, waitFor, screen, fireEvent } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import UpravitNabidku from "./UpravitNabidku";
import { useNabidkaAPI } from "src/api/nabidka/nabidkaAPI";
import { useCodeListAPI } from "src/api/code_list/code_listAPI";
import { useUserAPI } from "src/api/user/userAPI";
import { useUser } from "@hooks/UserProvider";
import { useMessage } from "@hooks/MessageContext";
import User from "@auth/UserObj";

jest.mock("src/api/nabidka/nabidkaAPI");
jest.mock("src/api/code_list/code_listAPI");
jest.mock("src/api/user/userAPI");
jest.mock("@hooks/UserProvider");
jest.mock("@hooks/MessageContext");
jest.mock("@core/Button/BackButton", () => () => <button />);
jest.mock("@components/Forms/NabidkaForm", () => ({ handleSubmit }) => (
  <div data-testid="nabidka-form">
    <button onClick={() => handleSubmit()}>Uložit</button>
  </div>
));

test("editace načítá nabídku přes employer endpoint, ne přes katalogový (F-8)", async () => {
  const getEmployerNabidkaById = jest.fn().mockResolvedValue({
    practice_id: 28,
    title: "Nabidka",
    subject: { subject_id: 4 },
    contact_user: 26,
  });
  const getNabidkaById = jest.fn();

  useNabidkaAPI.mockReturnValue({ getEmployerNabidkaById, getNabidkaById, updateNabidka: jest.fn(), calculateEndDate: jest.fn() });
  useCodeListAPI.mockReturnValue({ getUniqueSubjects: jest.fn().mockResolvedValue([]) });
  useUserAPI.mockReturnValue({ getOrganizationUsers: jest.fn().mockResolvedValue([]) });
  const user = new User();
  user.setUser({ role: "OWNER", user_id: 26, username: "org", email: "org@test.cz" });
  useUser.mockReturnValue({ user });
  useMessage.mockReturnValue({ addMessage: jest.fn() });

  render(
    <MemoryRouter initialEntries={["/upravit-nabidku/28"]}>
      <Routes>
        <Route path="/upravit-nabidku/:id" element={<UpravitNabidku />} />
      </Routes>
    </MemoryRouter>,
  );

  await waitFor(() => expect(getEmployerNabidkaById).toHaveBeenCalledWith("28"));
  expect(getNabidkaById).not.toHaveBeenCalled();
});

test("po úspěšné úpravě zobrazí potvrzovací toast (A-L1-06/H-02)", async () => {
  const getEmployerNabidkaById = jest.fn().mockResolvedValue({
    practice_id: 28,
    title: "Nabidka",
    description: "Popis",
    responsibilities: "Náplň",
    available_positions: 2,
    start_date: "01.02.2026",
    end_date: "01.06.2026",
    coefficient: "1",
    subject: { subject_id: 4 },
    contact_user: 26,
    mentor_name: "Mentor",
    contact_email: "mentor@test.cz",
  });
  const updateNabidka = jest.fn().mockResolvedValue({ practice_id: 28 });
  const addMessage = jest.fn();

  useNabidkaAPI.mockReturnValue({
    getEmployerNabidkaById,
    getNabidkaById: jest.fn(),
    updateNabidka,
    calculateEndDate: jest.fn().mockResolvedValue("01.06.2026"),
  });
  useCodeListAPI.mockReturnValue({ getUniqueSubjects: jest.fn().mockResolvedValue([]) });
  useUserAPI.mockReturnValue({ getOrganizationUsers: jest.fn().mockResolvedValue([]) });
  const user = new User();
  user.setUser({ role: "OWNER", user_id: 26, username: "org", email: "org@test.cz" });
  useUser.mockReturnValue({ user });
  useMessage.mockReturnValue({ addMessage });

  render(
    <MemoryRouter initialEntries={["/upravit-nabidku/28"]}>
      <Routes>
        <Route path="/upravit-nabidku/:id" element={<UpravitNabidku />} />
      </Routes>
    </MemoryRouter>,
  );

  fireEvent.click(await screen.findByText("Uložit"));

  await waitFor(() =>
    expect(addMessage).toHaveBeenCalledWith("Nabídka byla úspěšně aktualizována", "S")
  );
});
