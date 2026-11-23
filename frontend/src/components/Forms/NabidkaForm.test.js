import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import NabidkaForm from '@components/Forms/NabidkaForm';


// Explicit mocks for components used in NabidkaForm
jest.mock('@core/Form/DatePicker', () => ({ id, label, value, onChange }) => (
  <input
    data-testid={`datepicker-${id}`}
    aria-label={label}
    value={value || ''}
    onChange={(e) => onChange({ [id]: e.target.value })}
  />
));

jest.mock('@core/Form/DropDown', () => ({ id, label, options, value, onChange }) => (
  <select
    data-testid={`dropdown-${id}`}
    aria-label={label}
    value={value || ''}
    onChange={(e) => onChange({ [id]: e.target.value })}
  >
    {options.map(opt => (
      <option key={opt.value} value={opt.value}>{opt.label}</option>
    ))}
  </select>
));

describe('NabidkaForm Component', () => {
  const mockOrganizationUsers = [
    { label: 'User 1', value: 1 },
    { label: 'User 2', value: 2 },
  ];
  const mockSubjects = [
    { label: 'Subject A', value: 101 },
    { label: 'Subject B', value: 102 },
  ];
  const mockFormData = {
    start_date: '01.01.2025',
    coefficient: '1',
    contact_user: 1,
    subject_id: 101,
    available_positions: '5',
    title: 'Test Offer',
    description: 'Test Description',
    responsibilities: 'Test Responsibilities',
  };
  const mockHandleChange = jest.fn();
  const mockHandleSubmit = jest.fn();

  test('renders all form fields', () => {
    render(
        <NabidkaForm
          organizationUsers={mockOrganizationUsers}
          subjects={mockSubjects}
          formData={mockFormData}
          handleChange={mockHandleChange}
          handleSubmit={mockHandleSubmit}
        />
    );

    expect(screen.getByText('Nový inzerát')).toBeInTheDocument();
    expect(screen.getByLabelText("Termín od")).toBeInTheDocument();
    expect(screen.getByLabelText("Termín do")).toBeInTheDocument();
    expect(screen.getByTestId('datepicker-start_date')).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: "Úvazek" })).toBeInTheDocument();
    expect(screen.getByTestId('datepicker-end_date')).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: "Kontaktní osoba" })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: "Přiřazený předmět" })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: "Počet míst" })).toBeInTheDocument();
    expect(screen.getByLabelText("Název pozice")).toBeInTheDocument();
    expect(screen.getByLabelText("Popis stáže")).toBeInTheDocument();
    expect(screen.getByLabelText("Popis náplně")).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Publikovat inzerát/i })).toBeInTheDocument();
  });

  test('displays form data correctly', () => {
    render(
        <NabidkaForm
          organizationUsers={mockOrganizationUsers}
          subjects={mockSubjects}
          formData={mockFormData}
          handleChange={mockHandleChange}
          handleSubmit={mockHandleSubmit}
        />
    );

    expect(screen.getByLabelText("Název pozice")).toHaveValue('Test Offer');
    expect(screen.getByLabelText("Popis stáže")).toHaveValue('Test Description');
    expect(screen.getByLabelText("Popis náplně")).toHaveValue('Test Responsibilities');
    expect(screen.getByLabelText("Kontaktní osoba")).toHaveValue('1'); // value of the selected option
  });

  test('calls handleChange on input change', () => {
    render(
        <NabidkaForm
          organizationUsers={mockOrganizationUsers}
          subjects={mockSubjects}
          formData={mockFormData}
          handleChange={mockHandleChange}
          handleSubmit={mockHandleSubmit}
        />
    );

    const titleInput = screen.getByLabelText("Název pozice");
    fireEvent.change(titleInput, { target: { value: 'New Title' } });
    expect(mockHandleChange).toHaveBeenCalledWith({ title: 'New Title' });

    const descriptionInput = screen.getByLabelText("Popis stáže");
    fireEvent.change(descriptionInput, { target: { value: 'New Description' } });
    expect(mockHandleChange).toHaveBeenCalledWith({ description: 'New Description' });
  });

  test('calls handleSubmit on button click', () => {
    render(
        <NabidkaForm
          organizationUsers={mockOrganizationUsers}
          subjects={mockSubjects}
          formData={mockFormData}
          handleChange={mockHandleChange}
          handleSubmit={mockHandleSubmit}
        />
    );

    const submitButton = screen.getByRole('button', { name: /Publikovat inzerát/i });
    fireEvent.click(submitButton);
    expect(mockHandleSubmit).toHaveBeenCalledTimes(1);
  });

  test('v režimu editace zůstává tlačítko „Uložit změny" a nadpis Údaje nabídky', () => {
    render(
        <NabidkaForm
          organizationUsers={mockOrganizationUsers}
          subjects={mockSubjects}
          formData={mockFormData}
          handleChange={mockHandleChange}
          handleSubmit={mockHandleSubmit}
          isEdit={true}
        />
    );

    expect(screen.getByText('Údaje nabídky')).toBeInTheDocument();
    expect(screen.queryByText('Nový inzerát')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Uložit změny/i })).toBeInTheDocument();
  });

  test('displays errors for specific fields', () => {
    const mockErrors = {
      title: 'Název je povinný.',
      description: 'Popis je povinný.',
    };
    render(
        <NabidkaForm
          organizationUsers={mockOrganizationUsers}
          subjects={mockSubjects}
          formData={{}} // Prázdná data pro zobrazení chyb
          handleChange={mockHandleChange}
          handleSubmit={mockHandleSubmit}
          errors={mockErrors}
        />
    );

    expect(screen.getByText('Název je povinný.')).toBeInTheDocument();
    expect(screen.getByLabelText("Název pozice")).toHaveClass('border-red-500'); // Assuming TextField applies this class

    expect(screen.getByText('Popis je povinný.')).toBeInTheDocument();
    expect(screen.getByLabelText("Popis stáže")).toHaveClass('border-red-500'); // Assuming TextBox applies this class
  });

  test('categorized skills retain commas while typing and submit parsed values', () => {
    const Harness = () => {
      const [formData, setFormData] = React.useState({ ...mockFormData, skills: [] });
      return <>
        <NabidkaForm organizationUsers={mockOrganizationUsers} subjects={mockSubjects} formData={formData} handleChange={(change) => setFormData((old) => ({ ...old, ...(change.target ? { [change.target.id]: change.target.value } : change) }))} handleSubmit={() => mockHandleSubmit(formData)} />
        <output data-testid="skills-value">{JSON.stringify(formData.skills)}</output>
      </>;
    };
    render(<Harness />);
    const input = screen.getByLabelText("Technologie");
    for (const value of ['R', 'Re', 'Rea', 'Reac', 'React', 'React,', 'React, ', 'React, J', 'React, Je', 'React, Jes', 'React, Jest']) {
      fireEvent.change(input, { target: { value } });
    }
    expect(input).toHaveValue('React, Jest');
    fireEvent.click(screen.getByRole('button', { name: /Publikovat inzerát/i }));
    expect(mockHandleSubmit).toHaveBeenCalledWith(expect.objectContaining({
      skills: { technologies: ['React', 'Jest'], tools: [], methodologies: [] },
    }));
  });

  test('legacy skill arrays initialize in technologies', () => {
    render(<NabidkaForm organizationUsers={mockOrganizationUsers} subjects={mockSubjects}
      formData={{ ...mockFormData, skills: ['React', 'Jest'] }} handleChange={mockHandleChange} handleSubmit={mockHandleSubmit} />);
    expect(screen.getByLabelText("Technologie")).toHaveValue('React, Jest');
  });
});
