import RFB from '/novnc/core/rfb.js';
import {supportsWebCodecsH264Decode} from '/novnc/core/util/browser.js';
import {encodings} from '/novnc/core/encodings.js';

// UltraVNC pairs RichCursor with PointerPos. Without both, it can draw the
// pointer into the framebuffer, where noVNC's cursor controls cannot reach it.
const pointerPosition = -232;

export default class RecoveryRFB extends RFB {
  constructor(screen, url) {
    super(screen, url);
    this._screen.style.position = 'relative';
    this.hostCursorLayer = document.createElement('div');
    Object.assign(this.hostCursorLayer.style, {position: 'absolute', pointerEvents: 'none', overflow: 'hidden'});
    this.hostCursor = document.createElement('img');
    this.hostCursor.alt = '';
    this.hostCursor.draggable = false;
    this.hostCursor.className = 'recovery-host-cursor';
    Object.assign(this.hostCursor.style, {position: 'absolute', pointerEvents: 'none'});
    this.hostCursor.hidden = true;
    this.hostCursorLayer.appendChild(this.hostCursor);
    this._screen.appendChild(this.hostCursorLayer);
    this.setCursorMode('none');
  }

  setCursorMode(mode) {
    this.cursorMode = mode;
    this._drawHostCursor();
  }

  setInputPaused(paused) {
    if (this.viewOnly === paused) return;
    if (paused) {
      // Release existing noVNC input before viewOnly starts dropping packets.
      this.blur();
      clearTimeout(this._mouseMoveTimer);
      this._mouseMoveTimer = null;
      if (this._mouseButtonMask) this._handleMouseButton(this._mousePos.x, this._mousePos.y, 0);
    }
    this.viewOnly = paused;
  }

  retire() {
    this._screen.style.visibility = 'hidden';
    this.disconnect();
  }

  _handleMouseButton(x, y, buttons) {
    this._mousePos = {x, y};
    super._handleMouseButton(x, y, buttons);
  }

  _sendEncodings() {
    // Match the pinned noVNC 1.6 preferences and add UltraVNC's PointerPos.
    const preferences = [encodings.encodingCopyRect];
    if (this._fbDepth === 24) {
      if (supportsWebCodecsH264Decode) preferences.push(encodings.encodingH264);
      preferences.push(encodings.encodingTight, encodings.encodingTightPNG,
        encodings.encodingZRLE, encodings.encodingJPEG, encodings.encodingHextile,
        encodings.encodingRRE, encodings.encodingZlib);
    }
    preferences.push(encodings.encodingRaw,
      encodings.pseudoEncodingQualityLevel0 + this._qualityLevel,
      encodings.pseudoEncodingCompressLevel0 + this._compressionLevel,
      encodings.pseudoEncodingDesktopSize, encodings.pseudoEncodingLastRect,
      encodings.pseudoEncodingQEMUExtendedKeyEvent, encodings.pseudoEncodingQEMULedEvent,
      encodings.pseudoEncodingExtendedDesktopSize, encodings.pseudoEncodingXvp,
      encodings.pseudoEncodingFence, encodings.pseudoEncodingContinuousUpdates,
      encodings.pseudoEncodingDesktopName, encodings.pseudoEncodingExtendedClipboard,
      encodings.pseudoEncodingExtendedMouseButtons);
    if (this._fbDepth === 24) {
      preferences.push(encodings.pseudoEncodingVMwareCursor, encodings.pseudoEncodingCursor,
        pointerPosition);
    }
    RFB.messages.clientEncodings(this._sock, preferences);
  }

  _handleRect() {
    if (this._FBU.encoding !== pointerPosition) return super._handleRect();
    this.hostPosition = {x: this._FBU.x, y: this._FBU.y};
    this._drawHostCursor();
    return true;
  }

  _refreshCursor() {
    // Never also paint noVNC's native cursor or its touch fallback canvas.
    this._drawHostCursor();
  }

  _updateScale() {
    super._updateScale();
    this._drawHostCursor();
  }

  _drawHostCursor() {
    if (!this.hostCursor) return;
    const image = this._cursorImage;
    const position = this.hostPosition;
    const visible = this.cursorMode !== 'host' && position && image.w && image.h &&
      position.x < this._fbWidth && position.y < this._fbHeight;
    this.hostCursor.hidden = !visible;
    this._canvas.style.setProperty('--remote-cursor', visible ? 'none' : 'default');
    if (!visible) return;

    if (this.drawnCursor !== image) {
      const {rgbaPixels, w, h} = image;
      const bitmap = document.createElement('canvas');
      bitmap.width = w;
      bitmap.height = h;
      bitmap.getContext('2d').putImageData(new ImageData(new Uint8ClampedArray(rgbaPixels), w, h), 0, 0);
      this.hostCursor.src = bitmap.toDataURL();
      this.drawnCursor = image;
    }
    const scale = this._display.scale;
    const canvasRect = this._canvas.getBoundingClientRect();
    const screenRect = this._screen.getBoundingClientRect();
    Object.assign(this.hostCursorLayer.style, {
      left: `${canvasRect.left - screenRect.left + this._screen.scrollLeft}px`,
      top: `${canvasRect.top - screenRect.top + this._screen.scrollTop}px`,
      width: `${canvasRect.width}px`,
      height: `${canvasRect.height}px`,
    });
    Object.assign(this.hostCursor.style, {
      left: `${(position.x - image.hotx) * scale}px`,
      top: `${(position.y - image.hoty) * scale}px`,
      width: `${image.w * scale}px`,
      height: `${image.h * scale}px`,
    });
  }
}
