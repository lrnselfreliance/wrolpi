import React from "react";
import {PageContainer, useTitle} from "./Common";
import {Button, Header, Panel, Table} from "./ui";
import {QRCodeButton} from "./QRCode";

const bitcoinAddress = '1mi1ddLSd6LmkuwJd1ttZsKuED724vYjS';
const bitcoinContent = `bitcoin:${bitcoinAddress}`;
const ethereumAddress = '0xC27C39b31A3a9D12C345A58aFe8a42a2e1eb0448';
const ethereumContent = `ethereum:${ethereumAddress}`;
const litecoinAddress = `LKngzDZUZcggxk2fTAZYmBcksLBMrnhioA`;
const litecoinContent = `litecoin:${litecoinAddress}`;
const moneroAddress = '87jv2NpGb5sbUwk7zYYwEY5RAoh1jRfTo4d1BAewVdJJFKg2bDF2UXtLfTc8LZkkSagDsnJyevLpZaZ846QHcLDjUenBrcY';
const moneroContent = `monero:${moneroAddress};`

function CoinQRButton({qrCodeValue, header, buttonColor}) {
    return <QRCodeButton value={qrCodeValue} label={`Show ${header} QR code`} header={header}
                         color={buttonColor}/>;
}

function CoinRow({header, qrCodeValue, address, buttonColor}) {
    return <>
        <Header as='h3'>{header}</Header>
        <Table>
            <Table.Body>
                <Table.Row>
                    <Table.Cell style={{width: '1%', whiteSpace: 'nowrap'}}>
                        <CoinQRButton qrCodeValue={qrCodeValue} header={header} buttonColor={buttonColor}/>
                    </Table.Cell>
                    <Table.Cell style={{textAlign: 'left'}}>
                        <pre>{address}</pre>
                    </Table.Cell>
                </Table.Row>
            </Table.Body>
        </Table>
    </>
}

export function DonatePage() {
    useTitle('Donate');

    return <PageContainer>
        <Panel>
            <Header as='h1'>Donate</Header>
            <Header as='h3'>We appreciate any support you can provide to WROLPi!</Header>

            <p>
                <Button
                    size='xl'
                    icon='paypal'
                    component='a'
                    role='primary'
                    href='https://www.paypal.com/donate/?hosted_button_id=ZH2CN92SMJ66N'
                    rel='noopener noreferrer'
                    target='_blank'
                >
                    Donate on PayPal
                </Button>
            </p>

            <CoinRow header='Monero' qrCodeValue={moneroContent} address={moneroAddress} buttonColor='orange'/>
            <CoinRow header='Litecoin' qrCodeValue={litecoinContent} address={litecoinAddress} buttonColor='grey'/>
            <CoinRow header='Ethereum' qrCodeValue={ethereumContent} address={ethereumAddress} buttonColor='blue'/>
            <CoinRow header='Bitcoin' qrCodeValue={bitcoinContent} address={bitcoinAddress} buttonColor='yellow'/>
        </Panel>
    </PageContainer>;
}
