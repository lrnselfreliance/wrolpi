// QR codes for a phone to scan: the code itself, a modal which shows one, and a button which opens it.
import React, {useState} from "react";
import QRCode from "react-qr-code";
import {IconButton, Modal} from "./ui";

// A scannable QR code of `value`.  `style` adds to (or replaces) the white field around it.
export function QRCodeImage({value, size = 300, style}) {
    // `media`: a QR code needs real black-on-white contrast to scan, so its white field is filtered
    // as a unit by night mode rather than sitting on screen as a lit panel.
    return <div className='media'
                style={{display: 'inline-block', backgroundColor: '#ffffff', padding: '1em', ...style}}>
        <QRCode value={value} size={size} title={value}/>
    </div>;
}

// A modal which shows a QR code of `value`, then `children` (if any) beneath it.
export function QRCodeModal({open, onClose, header, value, children}) {
    return <Modal size='small' open={open} onClose={onClose} closeIcon>
        {header && <Modal.Header>{header}</Modal.Header>}
        <Modal.Content>
            <QRCodeImage value={value}/>
            {children}
        </Modal.Content>
    </Modal>;
}

// A QR code icon button which opens a QRCodeModal of `value`.  `label` names the button; the modal's
// header defaults to it.
export function QRCodeButton({value, label, header, color, size, children}) {
    const [open, setOpen] = useState(false);
    return <>
        <IconButton icon='qrcode' label={label} color={color} size={size} onClick={() => setOpen(true)}/>
        <QRCodeModal open={open} onClose={() => setOpen(false)} header={header ?? label} value={value}>
            {children}
        </QRCodeModal>
    </>;
}
