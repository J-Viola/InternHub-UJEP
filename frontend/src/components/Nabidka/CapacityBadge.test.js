import React from 'react';
import { render, screen } from '@testing-library/react';
import CapacityBadge from './CapacityBadge';

describe('CapacityBadge', () => {
    test('renders occupied count', () => {
        render(<CapacityBadge approvedApplications={1} availablePositions={2} />);
        expect(screen.getByText('1/2 obsazeno')).toBeInTheDocument();
        expect(screen.queryByText('plná')).not.toBeInTheDocument();
    });

    test('marks full capacity', () => {
        render(<CapacityBadge approvedApplications={2} availablePositions={2} />);
        expect(screen.getByText('2/2 obsazeno')).toBeInTheDocument();
        expect(screen.getByText('plná')).toBeInTheDocument();
    });

    test('supports custom prefix and suffix', () => {
        render(<CapacityBadge approvedApplications={0} availablePositions={3} prefix="Obsazenost: " suffix="" />);
        expect(screen.getByText('Obsazenost: 0/3')).toBeInTheDocument();
    });

    test('renders nothing without available positions', () => {
        const { container } = render(<CapacityBadge approvedApplications={0} availablePositions={null} />);
        expect(container).toBeEmptyDOMElement();
    });
});
