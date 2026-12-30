import React from "react";
import {ChannelEditPage, ChannelNewPage} from "./Channels";

describe('Channels Page', () => {
    beforeEach(() => {
        // Do not return directories for these tests.
        cy.intercept('POST', '**/api/files/search_directories', {
            statusCode: 200,
            body: {
                is_dir: true, channel_directories: [], domain_directories: [],
                directories: [{path: "some directory", name: "some directory"}],
            },
        }).as('searchDirectories');
    });

    it('New Channel page can be rendered', () => {
        cy.mountWithTags(
            <ChannelNewPage/>,
            {initialEntries: ['/videos/channels/new']}
        );
        cy.get('input[name="name"]').should('be.visible');
        cy.wait('@searchDirectories');
    });

    it('Save is disabled until name and directory are filled', () => {
        cy.intercept('POST', '**/api/videos/channels', {statusCode: 201}).as('createChannel');
        cy.mountWithTags(
            <ChannelNewPage/>,
            {initialEntries: ['/videos/channels/new']}
        );
        cy.wait('@searchDirectories');

        // Empty form.
        cy.contains('button', 'Save').should('be.disabled');
        cy.contains('button', 'Save').click({force: true});

        // Only a name.
        cy.get('input[name="name"]').type('Some Channel');
        cy.get('input[name="name"]').should('have.value', 'Some Channel');
        cy.contains('button', 'Save').should('be.disabled');
        cy.contains('button', 'Save').click({force: true});

        // Only a directory.
        cy.get('input[name="name"]').clear();
        cy.get('#destination_search_form').type('videos/some channel');
        cy.get('#destination_search_form').blur();
        cy.contains('button', 'Save').should('be.disabled');
        cy.contains('button', 'Save').click({force: true});

        // Both.
        cy.get('input[name="name"]').type('Some Channel');
        cy.contains('button', 'Save').should('not.be.disabled');

        // A name of only whitespace is not a name.
        cy.get('input[name="name"]').clear();
        cy.get('input[name="name"]').type('   ');
        cy.get('input[name="name"]').should('have.value', '   ');
        cy.contains('button', 'Save').should('be.disabled');
        cy.contains('button', 'Save').click({force: true});

        // A directory of only whitespace is not a directory.
        cy.get('input[name="name"]').clear();
        cy.get('input[name="name"]').type('Some Channel');
        cy.contains('button', 'Save').should('not.be.disabled');
        cy.get('#destination_search_form').clear();
        cy.get('#destination_search_form').type('   ');
        cy.get('#destination_search_form').should('have.value', '   ');
        cy.contains('button', 'Save').should('be.disabled');
        cy.contains('button', 'Save').click({force: true});

        cy.get('@createChannel.all').should('have.length', 0);
    });

    it('Spaces around the name and directory are not sent', () => {
        cy.intercept('POST', '**/api/videos/channels', {
            statusCode: 201,
            headers: {Location: '/api/videos/channels/1'},
        }).as('createChannel');
        cy.intercept('GET', '**/api/videos/channels/1', {
            statusCode: 200,
            body: {channel: {id: 1, name: 'Some Channel', directory: 'videos/some channel'}},
        }).as('channelFetch');
        cy.mountWithTags(
            <ChannelNewPage/>,
            {initialEntries: ['/videos/channels/new']}
        );
        cy.wait('@searchDirectories');

        cy.get('input[name="name"]').type('  Some Channel ');
        cy.get('#destination_search_form').type(' videos/some channel  ');
        cy.contains('button', 'Save').click();

        cy.wait('@createChannel').its('request.body')
            .then(body => typeof body === 'string' ? JSON.parse(body) : body)
            .should('include', {name: 'Some Channel', directory: 'videos/some channel'});
    });

    it('A typed directory can be saved without leaving the directory field', () => {
        cy.intercept('POST', '**/api/videos/channels', {
            statusCode: 201,
            headers: {Location: '/api/videos/channels/1'},
        }).as('createChannel');
        cy.intercept('GET', '**/api/videos/channels/1', {
            statusCode: 200,
            body: {channel: {id: 1, name: 'Some Channel', directory: 'videos/some channel'}},
        }).as('channelFetch');
        cy.mountWithTags(
            <ChannelNewPage/>,
            {initialEntries: ['/videos/channels/new']}
        );
        cy.wait('@searchDirectories');

        cy.get('input[name="name"]').type('Some Channel');
        // The directory field keeps focus: no suggestion is chosen and it is not blurred.
        cy.get('#destination_search_form').type('videos/some channel');
        cy.get('#destination_search_form').should('be.focused');
        cy.contains('button', 'Save').should('not.be.disabled');
        cy.contains('button', 'Save').click();

        cy.wait('@createChannel').its('request.body')
            .then(body => typeof body === 'string' ? JSON.parse(body) : body)
            .should('include', {name: 'Some Channel', directory: 'videos/some channel'});
        cy.contains('Channel created').should('be.visible');
    });

    it('Edit Channel page can be rendered', () => {
        cy.intercept('GET', '**/api/videos/channels/1', {
            statusCode: 200,
            body: {
                channel: {
                    name: 'Editing Channel',
                    tag_name: 'Automotive',
                    id: 1,
                    directory: 'some directory',
                    rss_url: 'https://example.com/rss-feed',
                    downloads: [],
                    statistics: {
                        size: 1,
                        largest_video: 2,
                        video_count: 3,
                        length: 4,
                        video_tags: 5,
                    }
                }
            },
        }).as('channelFetch');

        cy.mountWithTags(
            <ChannelEditPage/>,
            {initialEntries: ['/videos/channel/1/edit']}
        );
        cy.wait('@channelFetch');
        cy.wait('@searchDirectories'); // Needed in CI.
        cy.wait(500);
        cy.get('input[name="name"]').should('be.visible');
        cy.get('input[name="name"]').should('have.value', 'Editing Channel');
        cy.get('.wrolpi-tag').contains('Automotive').should('be.visible');
    });
});
