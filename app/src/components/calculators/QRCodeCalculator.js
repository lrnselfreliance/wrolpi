import React from "react";
import {QRCodeImage} from "../QRCode";
import {Header, Stack, TextInput} from "../ui";
import {Media} from "../../contexts/contexts";

export function QRCodeCalculator() {
    const [value, setValue] = React.useState('');

    return <Stack>
        <Header as='h1'>QR Code Calculator</Header>
        <TextInput value={value} onChange={e => setValue(e.target.value)} placeholder='Enter link, etc.'/>
        <Media at='mobile'>
            <QRCodeImage value={value} size={300}
                         style={{display: 'block', margin: '0 auto', width: '332px', padding: '16px'}}/>
        </Media>
        <Media greaterThanOrEqual='tablet'>
            <QRCodeImage value={value} size={600}
                         style={{display: 'block', margin: '0 auto', maxWidth: '632px', width: '100%', padding: '16px'}}/>
        </Media>
    </Stack>
}
