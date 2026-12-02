import React, { useEffect } from 'react';
import { X, Download, ExternalLink } from 'lucide-react';
import { getAssetUrl } from '../api';

interface ImageLightboxModalProps {
  imageUrl: string | null;
  onClose: () => void;
}

export const ImageLightboxModal: React.FC<ImageLightboxModalProps> = ({
  imageUrl,
  onClose,
}) => {
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose();
      }
    };
    if (imageUrl) {
      window.addEventListener('keydown', handleKeyDown);
    }
    return () => {
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, [imageUrl, onClose]);

  if (!imageUrl) return null;

  const resolvedUrl = getAssetUrl(imageUrl);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      {/* Backdrop */}
      <div
        className="fixed inset-0 bg-black/90 backdrop-blur-md transition-opacity"
        onClick={onClose}
      />

      {/* Modal Dialog */}
      <div className="relative z-10 max-w-4xl max-h-[92dvh] flex flex-col items-center animate-in fade-in zoom-in-95 duration-150">
        {/* Top Action Bar */}
        <div className="w-full flex items-center justify-between pb-3 px-1 text-zinc-300">
          <span className="text-xs font-mono text-zinc-400">Reference Image</span>
          <div className="flex items-center gap-2">
            <a
              href={resolvedUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="p-1.5 rounded-lg bg-zinc-900 hover:bg-zinc-800 text-zinc-300 hover:text-white transition-all"
              title="Open full size in new tab"
            >
              <ExternalLink className="w-4 h-4" />
            </a>
            <a
              href={resolvedUrl}
              download="reference-image"
              className="p-1.5 rounded-lg bg-zinc-900 hover:bg-zinc-800 text-zinc-300 hover:text-white transition-all"
              title="Download image"
            >
              <Download className="w-4 h-4" />
            </a>
            <button
              type="button"
              onClick={onClose}
              className="p-1.5 rounded-lg bg-zinc-900 hover:bg-zinc-800 text-zinc-300 hover:text-white transition-all ml-1"
              aria-label="Close image preview"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Image Frame */}
        <div className="relative rounded-2xl overflow-hidden border border-zinc-800 bg-zinc-950 shadow-2xl flex items-center justify-center">
          <img
            src={resolvedUrl}
            alt="Reference preview"
            className="max-h-[82dvh] max-w-[92vw] sm:max-w-[85vw] object-contain select-none"
            onError={(e) => {
              const img = e.currentTarget;
              if (!img.src.includes('/promptforge') && img.src.includes('/api/uploads/')) {
                img.src = img.src.replace('/api/uploads/', '/promptforge/api/uploads/');
              }
            }}
          />
        </div>
      </div>
    </div>
  );
};
