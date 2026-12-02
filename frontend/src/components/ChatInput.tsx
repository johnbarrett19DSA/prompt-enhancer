import React, { useState, useRef, useEffect, forwardRef, useImperativeHandle } from 'react';
import { ArrowUp, Square, ImagePlus, X, SlidersHorizontal, Sparkles, Loader2, Minus, Plus } from 'lucide-react';
import * as api from '../api';

const DRAFT_PREFIX = 'promptforge_draft';
const getDraftKey = (sessId?: string | null) => `${DRAFT_PREFIX}_${sessId || 'global'}`;

interface SelectedImageState {
  file?: File;
  previewUrl: string;
  name: string;
  sizeStr: string;
  isExistingUrl?: boolean;
}

export interface ChatInputHandle {
  prefillDraft: (text: string, imageUrl?: string, targetWords?: number) => void;
}

interface ChatInputProps {
  onSendMessage: (message: string, imageUrl?: string, targetWords?: number) => void;
  onStopStreaming: () => void;
  isStreaming: boolean;
  isCatchingUp?: boolean;
  disabled?: boolean;
  sessionId?: string | null;
  targetWords: number;
  onTargetWordsChange: (words: number) => void;
}

const VERBOSITY_PRESETS = [
  { label: '100w', words: 100, hint: 'Concise' },
  { label: '250w', words: 250, hint: 'Standard' },
  { label: '500w', words: 500, hint: 'Detailed' },
  { label: '1000w', words: 1000, hint: 'Deep' },
  { label: '1500w', words: 1500, hint: 'Rich' },
  { label: '2000w', words: 2000, hint: 'Maximum' },
];

const SLIDER_GUIDES = [
  { words: 100, label: '100w' },
  { words: 250, label: '250w' },
  { words: 500, label: '500w' },
  { words: 1000, label: '1000w' },
  { words: 1500, label: '1500w' },
  { words: 2000, label: '2000w' },
];

function getVerbosityTier(words: number): string {
  if (words <= 120) return 'Concise Focal Point (Fast, Direct)';
  if (words <= 350) return 'Standard Composition (Balanced, FLUX/Midjourney)';
  if (words <= 650) return 'Rich Photographic (Subject, Lighting, Styling)';
  if (words <= 1150) return 'Deep Cinematic (Camera, Sensor, Micro-details)';
  if (words <= 1650) return 'Highly Detailed (Atmosphere, Textures, Scene)';
  return 'Exhaustive Opus (Full Environmental Architecture)';
}

export const ChatInput = forwardRef<ChatInputHandle, ChatInputProps>(({
  onSendMessage,
  onStopStreaming,
  isStreaming,
  isCatchingUp = false,
  disabled = false,
  sessionId = null,
  targetWords,
  onTargetWordsChange,
}, ref) => {
  const [text, setText] = useState(() => {
    try {
      const specific = localStorage.getItem(getDraftKey(sessionId));
      if (specific !== null) return specific;
      return localStorage.getItem(`${DRAFT_PREFIX}_global`) || localStorage.getItem('promptforge_draft_input') || '';
    } catch {
      return '';
    }
  });

  const [selectedImage, setSelectedImage] = useState<SelectedImageState | null>(null);
  const [isUploading, setIsUploading] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  const [showSlider, setShowSlider] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);

  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const prevSessionIdRef = useRef(sessionId);
  const textRef = useRef(text);
  textRef.current = text;

  useImperativeHandle(ref, () => ({
    prefillDraft: (newText: string, imageUrl?: string, newTargetWords?: number) => {
      setText(newText || '');
      try {
        const key = getDraftKey(sessionId);
        if (newText) {
          localStorage.setItem(key, newText);
          localStorage.setItem('promptforge_draft_input', newText);
        } else {
          localStorage.removeItem(key);
          localStorage.removeItem('promptforge_draft_input');
        }
      } catch {}

      setSelectedImage((prev) => {
        if (prev?.file && prev?.previewUrl) {
          URL.revokeObjectURL(prev.previewUrl);
        }
        if (imageUrl) {
          const filename = imageUrl.split('/').pop() || 'reference-image.jpg';
          return {
            previewUrl: imageUrl,
            name: filename,
            sizeStr: 'Restored reference',
            isExistingUrl: true,
          };
        }
        return null;
      });

      if (newTargetWords && newTargetWords >= 100 && newTargetWords <= 2000) {
        onTargetWordsChange(newTargetWords);
      }

      setTimeout(() => {
        if (textareaRef.current) {
          textareaRef.current.focus();
          const len = textareaRef.current.value.length;
          textareaRef.current.setSelectionRange(len, len);
          textareaRef.current.style.height = 'auto';
          const scrollHeight = textareaRef.current.scrollHeight;
          textareaRef.current.style.height = `${Math.min(scrollHeight, 140)}px`;
        }
      }, 50);
    },
  }), [sessionId, onTargetWordsChange]);

  // Sync draft when switching sessions
  useEffect(() => {
    if (prevSessionIdRef.current !== sessionId) {
      const currentText = textRef.current;
      if (prevSessionIdRef.current && currentText) {
        try {
          localStorage.setItem(getDraftKey(prevSessionIdRef.current), currentText);
        } catch {}
      }
      try {
        const draft = localStorage.getItem(getDraftKey(sessionId));
        if (draft !== null) {
          setText(draft);
        } else if (!prevSessionIdRef.current && currentText) {
          localStorage.setItem(getDraftKey(sessionId), currentText);
        } else {
          setText('');
        }
      } catch {
        setText('');
      }

      // Clear selected image attachment when switching sessions to prevent leaking images across sessions
      if (prevSessionIdRef.current) {
        setSelectedImage((curr) => {
          if (curr?.file && curr?.previewUrl) {
            URL.revokeObjectURL(curr.previewUrl);
          }
          return null;
        });
        setUploadError(null);
      }

      prevSessionIdRef.current = sessionId;
    }
  }, [sessionId]);

  // Clean up object URL when image changes or unmounts
  useEffect(() => {
    return () => {
      if (selectedImage?.file && selectedImage?.previewUrl) {
        URL.revokeObjectURL(selectedImage.previewUrl);
      }
    };
  }, [selectedImage]);

  // Auto-resize textarea
  useEffect(() => {
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto';
      const scrollHeight = textareaRef.current.scrollHeight;
      const nextHeight = Math.min(scrollHeight, 140);
      textareaRef.current.style.height = `${nextHeight}px`;
    }
  }, [text]);

  const formatFileSize = (bytes: number) => {
    if (bytes < 1024 * 1024) {
      return `${(bytes / 1024).toFixed(0)} KB`;
    }
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  };

  const processFile = (file: File) => {
    setUploadError(null);
    if (!file.type.startsWith('image/')) {
      setUploadError('Only image files (JPEG, PNG, WEBP, GIF) are supported.');
      return;
    }
    if (file.size > 15 * 1024 * 1024) {
      setUploadError('Image exceeds max allowed size of 15MB.');
      return;
    }

    if (selectedImage?.previewUrl) {
      URL.revokeObjectURL(selectedImage.previewUrl);
    }

    const previewUrl = URL.createObjectURL(file);
    setSelectedImage({
      file,
      previewUrl,
      name: file.name,
      sizeStr: formatFileSize(file.size),
    });
  };

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files;
    if (files && files.length > 0) {
      processFile(files[0]);
    }
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setIsDragging(false);
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      processFile(e.dataTransfer.files[0]);
    }
  };

  const handlePaste = (e: React.ClipboardEvent) => {
    if (e.clipboardData.files && e.clipboardData.files.length > 0) {
      for (let i = 0; i < e.clipboardData.files.length; i++) {
        const item = e.clipboardData.files[i];
        if (item.type.startsWith('image/')) {
          e.preventDefault();
          processFile(item);
          break;
        }
      }
    }
  };

  const handleClearImage = () => {
    if (selectedImage?.file && selectedImage?.previewUrl) {
      URL.revokeObjectURL(selectedImage.previewUrl);
    }
    setSelectedImage(null);
    setUploadError(null);
  };

  const handleChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const val = e.target.value;
    setText(val);
    try {
      const key = getDraftKey(sessionId);
      if (val) {
        localStorage.setItem(key, val);
        localStorage.setItem('promptforge_draft_input', val);
      } else {
        localStorage.removeItem(key);
        localStorage.removeItem('promptforge_draft_input');
      }
    } catch {}
  };

  const handleSubmit = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (isStreaming || isCatchingUp) {
      onStopStreaming();
      return;
    }

    const trimmed = text.trim();
    if ((!trimmed && !selectedImage) || disabled || isUploading) return;

    let uploadedUrl: string | undefined = undefined;

    if (selectedImage) {
      if (selectedImage.isExistingUrl || !selectedImage.file) {
        uploadedUrl = selectedImage.previewUrl;
      } else {
        setIsUploading(true);
        setUploadError(null);
        try {
          const uploadResult = await api.uploadImage(selectedImage.file);
          uploadedUrl = uploadResult.url;
        } catch (err: any) {
          console.error('Image upload failed:', err);
          setUploadError(err.message || 'Failed to upload image. Please try again.');
          setIsUploading(false);
          return;
        } finally {
          setIsUploading(false);
        }
      }
    }

    onSendMessage(trimmed, uploadedUrl, targetWords);

    setText('');
    handleClearImage();

    try {
      localStorage.removeItem(getDraftKey(sessionId));
      localStorage.removeItem('promptforge_draft_input');
    } catch {}

    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto';
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSubmit();
    }
  };

  return (
    <div
      onDragOver={(e) => {
        e.preventDefault();
        setIsDragging(true);
      }}
      onDragLeave={() => setIsDragging(false)}
      onDrop={handleDrop}
      className={`flex-none bg-black/95 backdrop-blur-md border-t px-3 pt-2 pb-[max(0.75rem,env(safe-area-inset-bottom))] z-20 transition-colors ${
        isDragging ? 'border-zinc-500 bg-zinc-950/90' : 'border-zinc-800/80'
      }`}
    >
      <div className="max-w-4xl mx-auto space-y-2">
        {/* Top Control Bar: Verbosity Presets + Slider Toggle */}
        <div className="flex items-center justify-between text-xs text-zinc-400 px-1 select-none">
          {/* Left: Quick Verbosity Presets */}
          <div className="flex items-center gap-1.5 overflow-x-auto no-scrollbar py-0.5">
            <span className="text-[10px] font-semibold uppercase tracking-wider text-zinc-500 flex items-center gap-1 mr-1 shrink-0">
              <Sparkles className="w-3 h-3 text-zinc-400" />
              <span>Length</span>
            </span>
            {VERBOSITY_PRESETS.map((p) => {
              const isSelected = targetWords === p.words;
              return (
                <button
                  key={p.words}
                  type="button"
                  onClick={() => onTargetWordsChange(p.words)}
                  title={`${p.hint} (~${p.words} words)`}
                  className={`px-2 py-0.5 rounded-md text-[11px] font-medium tracking-tight transition-all active:scale-95 shrink-0 ${
                    isSelected
                      ? 'bg-zinc-100 text-black font-semibold shadow-sm'
                      : 'bg-zinc-900/80 hover:bg-zinc-800 text-zinc-400 hover:text-zinc-200 border border-zinc-800/80'
                  }`}
                >
                  {p.label}
                </button>
              );
            })}
          </div>

          {/* Right: Custom Word-Count Badge & Slider Toggle */}
          <div className="flex items-center gap-1.5 shrink-0 pl-2">
            <button
              type="button"
              onClick={() => setShowSlider(!showSlider)}
              className={`flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-mono transition-all ${
                showSlider
                  ? 'bg-zinc-800 text-zinc-100 border border-zinc-700'
                  : 'bg-zinc-950 hover:bg-zinc-900 text-zinc-400 hover:text-zinc-200 border border-zinc-800'
              }`}
              title="Fine-tune target word count (100 - 2,000 words)"
            >
              <SlidersHorizontal className="w-3 h-3" />
              <span>{targetWords}w</span>
            </button>
          </div>
        </div>

        {/* Precision Word Count Slider Drawer */}
        {showSlider && (
          <div className="p-3 rounded-2xl bg-zinc-950/95 border border-zinc-800 shadow-xl animate-in fade-in slide-in-from-top-1 duration-150">
            {/* Header info */}
            <div className="flex items-center justify-between text-[11px] mb-2 font-mono">
              <div className="flex items-center gap-1.5 text-zinc-300">
                <span className="text-zinc-500">Target Budget:</span>
                <span className="font-semibold text-zinc-100 px-1.5 py-0.5 rounded bg-zinc-900 border border-zinc-800">
                  {targetWords} words
                </span>
              </div>
              <span className="text-[10px] text-zinc-400 truncate max-w-[210px] sm:max-w-none text-right">
                {getVerbosityTier(targetWords)}
              </span>
            </div>

            {/* Stepper + Slider Track Container */}
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => onTargetWordsChange(Math.max(100, targetWords - 50))}
                disabled={targetWords <= 100}
                className="p-1.5 rounded-lg bg-zinc-900 hover:bg-zinc-800 disabled:opacity-25 disabled:hover:bg-zinc-900 text-zinc-300 hover:text-white transition-all active:scale-95 touch-manipulation border border-zinc-800 shrink-0"
                title="Decrease by 50 words"
                aria-label="Decrease target words by 50"
              >
                <Minus className="w-3.5 h-3.5" />
              </button>

              <div className="flex-1 flex flex-col">
                <div className="relative py-1">
                  <input
                    type="range"
                    min="100"
                    max="2000"
                    step="50"
                    value={targetWords}
                    onChange={(e) => onTargetWordsChange(Number(e.target.value))}
                    style={{
                      background: `linear-gradient(to right, #f4f4f5 0%, #f4f4f5 ${((targetWords - 100) / 1900) * 100}%, #27272a ${((targetWords - 100) / 1900) * 100}%, #27272a 100%)`,
                    }}
                    className="promptforge-slider"
                    aria-label="Word count target slider"
                  />
                </div>

                {/* Mathematically Placed Tick Marks & Clickable Guidelines */}
                <div className="relative h-6 mt-1 select-none">
                  {SLIDER_GUIDES.map((g) => {
                    const pct = ((g.words - 100) / 1900) * 100;
                    const isCurrent = targetWords === g.words;
                    const isClose = Math.abs(targetWords - g.words) <= 75;

                    let alignClass = '-translate-x-1/2';
                    if (pct < 3) alignClass = 'translate-x-0';
                    else if (pct > 97) alignClass = '-translate-x-full';

                    return (
                      <div
                        key={g.words}
                        onClick={() => onTargetWordsChange(g.words)}
                        style={{ left: `${pct}%` }}
                        className={`absolute top-0 flex flex-col items-center cursor-pointer group touch-manipulation ${alignClass}`}
                        title={`Snap target to ${g.words} words`}
                      >
                        <div
                          className={`w-0.5 h-1.5 mb-1 rounded-full transition-colors ${
                            isCurrent
                              ? 'bg-zinc-100 h-2'
                              : isClose
                              ? 'bg-zinc-400'
                              : 'bg-zinc-700 group-hover:bg-zinc-400'
                          }`}
                        />
                        <span
                          className={`text-[10px] font-mono leading-none tracking-tight transition-all ${
                            isCurrent
                              ? 'text-zinc-100 font-bold scale-105'
                              : isClose
                              ? 'text-zinc-300 font-medium'
                              : 'text-zinc-500 group-hover:text-zinc-300'
                          }`}
                        >
                          {g.label}
                        </span>
                      </div>
                    );
                  })}
                </div>
              </div>

              <button
                type="button"
                onClick={() => onTargetWordsChange(Math.min(2000, targetWords + 50))}
                disabled={targetWords >= 2000}
                className="p-1.5 rounded-lg bg-zinc-900 hover:bg-zinc-800 disabled:opacity-25 disabled:hover:bg-zinc-900 text-zinc-300 hover:text-white transition-all active:scale-95 touch-manipulation border border-zinc-800 shrink-0"
                title="Increase by 50 words"
                aria-label="Increase target words by 50"
              >
                <Plus className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>
        )}

        {/* Selected Image Preview Attachment Bar */}
        {selectedImage && (
          <div className="flex items-center justify-between p-2 rounded-xl bg-zinc-950 border border-zinc-800 animate-in fade-in duration-150">
            <div className="flex items-center gap-2.5 min-w-0">
              <img
                src={api.getAssetUrl(selectedImage.previewUrl)}
                alt="Selected reference"
                className="w-11 h-11 rounded-lg object-cover border border-zinc-800 shrink-0"
                onError={(e) => {
                  const img = e.currentTarget;
                  if (!img.src.includes('/promptforge') && img.src.includes('/api/uploads/')) {
                    img.src = img.src.replace('/api/uploads/', '/promptforge/api/uploads/');
                  }
                }}
              />
              <div className="min-w-0">
                <div className="text-xs font-medium text-zinc-200 truncate">
                  {selectedImage.name}
                </div>
                <div className="text-[10px] text-zinc-500 font-mono">
                  {selectedImage.sizeStr} · Reference Image
                </div>
              </div>
            </div>
            <button
              type="button"
              onClick={handleClearImage}
              disabled={isUploading}
              className="p-1.5 rounded-lg text-zinc-500 hover:text-zinc-200 hover:bg-zinc-900 transition-all ml-2 shrink-0"
              aria-label="Remove image"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        )}

        {/* Upload Error Banner */}
        {uploadError && (
          <div className="text-xs text-red-400 bg-red-950/40 border border-red-900/60 p-2 rounded-xl font-mono">
            {uploadError}
          </div>
        )}

        {/* Chat Input Form */}
        <form
          onSubmit={handleSubmit}
          className="relative flex items-end gap-2 bg-zinc-950 border border-zinc-800 rounded-2xl p-2 shadow-2xl focus-within:border-zinc-700 transition-colors"
        >
          {/* Hidden File Picker Input */}
          <input
            type="file"
            ref={fileInputRef}
            onChange={handleFileChange}
            accept="image/png,image/jpeg,image/webp,image/gif"
            className="hidden"
          />

          {/* Image Upload Trigger Button */}
          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            disabled={isStreaming || isCatchingUp || isUploading || disabled}
            className={`flex items-center justify-center w-9 h-9 rounded-xl transition-all shrink-0 active:scale-95 ${
              selectedImage
                ? 'bg-zinc-800 text-zinc-100 border border-zinc-700'
                : 'text-zinc-400 hover:text-zinc-100 hover:bg-zinc-900'
            }`}
            aria-label="Attach reference image"
            title="Attach reference image (or drag/paste)"
          >
            <ImagePlus className="w-4 h-4 stroke-[1.75]" />
          </button>

          {/* Message Textarea */}
          <textarea
            ref={textareaRef}
            rows={1}
            value={text}
            onChange={handleChange}
            onKeyDown={handleKeyDown}
            onPaste={handlePaste}
            placeholder={
              isUploading
                ? "Uploading reference image..."
                : isCatchingUp
                ? "Completing generation on server..."
                : isStreaming
                ? "Streaming response..."
                : selectedImage
                ? "Describe desired modifications, or send empty to convert image..."
                : "Instruct prompt architect or refine iteration..."
            }
            disabled={disabled || isUploading}
            className="flex-1 bg-transparent px-2 py-1.5 text-zinc-100 placeholder-zinc-500 text-base resize-none focus:outline-none max-h-36 leading-normal select-text"
          />

          {/* Action Button: Stop Streaming OR Send */}
          {isStreaming || isCatchingUp ? (
            <button
              type="button"
              onClick={onStopStreaming}
              className="flex items-center justify-center w-9 h-9 rounded-xl bg-zinc-800 hover:bg-zinc-700 text-zinc-200 transition-all shrink-0 active:scale-95"
              aria-label="Stop generation"
            >
              <Square className="w-4 h-4 fill-current stroke-none" />
            </button>
          ) : (
            <button
              type="submit"
              disabled={(!text.trim() && !selectedImage) || disabled || isUploading}
              className="flex items-center justify-center w-9 h-9 rounded-xl bg-zinc-100 text-black hover:bg-white disabled:opacity-30 disabled:hover:bg-zinc-100 transition-all shrink-0 active:scale-95"
              aria-label="Send prompt refinement"
            >
              {isUploading ? (
                <Loader2 className="w-4 h-4 animate-spin text-black" />
              ) : (
                <ArrowUp className="w-4 h-4 stroke-[2.5]" />
              )}
            </button>
          )}
        </form>
      </div>
    </div>
  );
});

ChatInput.displayName = 'ChatInput';
