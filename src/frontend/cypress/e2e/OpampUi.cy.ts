// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0

const AGENT_COLUMNS = ['Name', 'Version', 'Health', 'Last seen', 'Instance ID'];
const COLLECTOR_INSTANCE_ID = '00000000-0000-7000-8000-000000000001';
const HIDDEN_AGENT_SECTIONS = [
  'Additional Configuration',
  'Save and Send to Agent',
  'OpAMP Connection Settings',
  'Rotate Client Certificate',
  'Accept and Offer Client Certificate',
  'Custom Messages',
];

const getAgentsTable = () => cy.contains('h2', 'Agents').nextAll('table');

const getAgentRow = (name: string) =>
  getAgentsTable()
    .find('tr')
    .filter((_, row) => row.querySelector('td')?.textContent?.trim() === name);

const getColumnIndex = (column: string) =>
  getAgentsTable()
    .find('th')
    .then($headers => Cypress._.map($headers, header => header.textContent?.trim()).indexOf(column));

const getAttributeValue = (attribute: string) =>
  cy
    .get('td')
    .filter((_, cell) => cell.textContent?.trim() === attribute)
    .next('td');

const openProductCatalogAgent = () => {
  cy.visit('/opamp/');
  getAgentRow('product-catalog').find('a[href^="agent?instanceid="]').click();
  cy.location('pathname').should('eq', '/opamp/agent');
};

describe('OpAMP server UI', () => {
  it('inspect agents on the OpAMP server page', () => {
    cy.log('step 1: open the OpAMP server page');
    cy.visit('/opamp/');
    cy.contains('h1', 'OpAMP Server').should('be.visible');

    cy.log('step 2: the agents table has the expected columns');
    getAgentsTable()
      .find('th')
      .should($headers => {
        expect(Cypress._.map($headers, header => header.textContent?.trim())).to.deep.eq(AGENT_COLUMNS);
      });

    cy.log('step 3: cart, product-catalog and the collector are listed');
    getAgentRow('cart').should('have.length', 1);
    getAgentRow('product-catalog').should('have.length', 1);
    getColumnIndex('Health').then(healthColumn => {
      getAgentRow('product-catalog').find('td').eq(healthColumn).should('have.text', 'Up');
    });
    getAgentsTable().contains('a', COLLECTOR_INSTANCE_ID).should('be.visible');

    cy.log('step 4: open the product-catalog agent');
    getAgentRow('product-catalog').find('a[href^="agent?instanceid="]').click();
    cy.location('pathname').should('eq', '/opamp/agent');

    cy.log('step 5: the agent page shows its attributes and certificate status');
    getAttributeValue('service.name').should('contain', 'product-catalog');
    getAttributeValue('telemetry.sdk.language').should('contain', 'go');
    cy.contains('Client did not supply a certificate.').should('be.visible');

    cy.log('step 6: the agent page does not offer configuration or certificate actions');
    HIDDEN_AGENT_SECTIONS.forEach(text => {
      cy.contains(text).should('not.exist');
    });

    cy.log('step 7: go back to the agents list');
    cy.contains('a', 'Back to Agents List').should('have.attr', 'href', '/opamp/').click();
    cy.location('pathname').should('eq', '/opamp/');
    getAgentRow('product-catalog').should('have.length', 1);
  });

  it('lists agents with name, version, health, last seen and instance id columns', () => {
    cy.visit('/opamp/');
    getAgentsTable()
      .find('th')
      .should($headers => {
        expect(Cypress._.map($headers, header => header.textContent?.trim())).to.deep.eq(AGENT_COLUMNS);
      });
  });

  it('lists the cart agent', () => {
    cy.visit('/opamp/');
    getAgentRow('cart').should('have.length', 1);
  });

  it('lists the product-catalog agent as up', () => {
    cy.visit('/opamp/');
    getColumnIndex('Health').then(healthColumn => {
      getAgentRow('product-catalog').find('td').eq(healthColumn).should('have.text', 'Up');
    });
  });

  it('lists the collector with its fixed instance id', () => {
    cy.visit('/opamp/');
    getAgentsTable().contains('a', COLLECTOR_INSTANCE_ID).should('be.visible');
  });

  it('shows the product-catalog agent attributes', () => {
    openProductCatalogAgent();
    getAttributeValue('service.name').should('contain', 'product-catalog');
    getAttributeValue('telemetry.sdk.language').should('contain', 'go');
  });

  it('reports the missing client certificate', () => {
    openProductCatalogAgent();
    cy.contains('Client did not supply a certificate.').should('be.visible');
  });

  it('does not offer configuration or certificate actions', () => {
    openProductCatalogAgent();
    HIDDEN_AGENT_SECTIONS.forEach(text => {
      cy.contains(text).should('not.exist');
    });
  });

  it('links back to the agents list', () => {
    openProductCatalogAgent();
    cy.contains('a', 'Back to Agents List').should('have.attr', 'href', '/opamp/').click();
    cy.location('pathname').should('eq', '/opamp/');
    cy.contains('h2', 'Agents').should('be.visible');
  });
});

export {};
