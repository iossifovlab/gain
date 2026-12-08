import { ComponentFixture, TestBed } from '@angular/core/testing';

import { NewAnnotatorComponent } from './new-annotator.component';
import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting } from '@angular/common/http/testing';
import { MAT_DIALOG_DATA, MatDialogRef } from '@angular/material/dialog';
import { map, Observable, of, throwError } from 'rxjs';
import { PipelineEditorService } from '../pipeline-editor.service';
import {
  AnnotatorConfig,
  AttributeData,
  AttributePage,
  AnnotatorConfigResource,
  ResourceAnnotator,
  ResourceAnnotatorConfigs,
  Resource,
  ResourcePage,
  AggregatorConfig,
  AttributeAggregatorsResponse,
  AttributeAggregatorState
} from './annotator';
import { FormBuilder, FormControl } from '@angular/forms';


const annotatorConfigMock = new AnnotatorConfig(
  'effect_annotator',
  'annotatorUrl',
  [
    new AnnotatorConfigResource(
      'gene_models',
      'resource',
      'gene_models',
      'hg19/gene_models/ccds_v201309',
      [
        'hg19/gene_models/refGene_v20190211',
        'hg38/gene_models/GENCODE/34/basic/ALL',
        'hg38/gene_models/GENCODE/34/basic/CHR'
      ],
      false,
      ''
    ),
    new AnnotatorConfigResource(
      'genome',
      'resource',
      'genome',
      '',
      ['hg38/genomes/GRCh38.p14', 't2t/genomes/t2t-chm13v2.0'],
      true,
      ''
    ),
    new AnnotatorConfigResource(
      'input_annotatable',
      'attribute',
      '',
      '',
      ['normalized_allele', 'hg19_annotatable'],
      true,
      'annotatable'
    )
  ]
);

const attributesMock = [
  new AttributeData('mpc', 'string', 'mpc', false, true, 'Missense badness, PolyPhen-2, and Constraint.'),
  new AttributeData(
    'effect_details',
    'bool',
    'effect_details',
    false,
    false,
    'Effect details for each affected transcript'
  ),
  new AttributeData('dbSNP_RS', 'string', 'dbSNP_RS', true, true, 'dbSNP ID (i.e. rs number)')
];

const attributePageMock = new AttributePage(attributesMock, 0, 1, 3);

const ymlResponse = `- gene_set_annotator:\n
  resource_id: gene_properties/gene_sets/autism\n
  input_gene_list: gene_list\n
  attributes:\n
  - "autism candidates from Iossifov PNAS 2015"\n
  - "autism candidates from Sanders Neuron 2015"\n 
  - "Yuen Scherer Nature 2017"\n
`;
class PipelineEditorServiceMock {
  public getAnnotators(): Observable<string[]> {
    return of(['effect_annotator', 'liftover_annotator', 'gene_set_annotator']);
  }

  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  public getAnnotatorConfig(annotator: string): Observable<AnnotatorConfig> {
    return of(annotatorConfigMock);
  }

  // eslint-disable-next-line @typescript-eslint/no-unused-vars, @stylistic/max-len
  public getAttributes(pipelineId: string, annotator: string, resources: object, searchValue?: string, page?: number): Observable<AttributePage> {
    return of(attributePageMock);
  }

  // eslint-disable-next-line @typescript-eslint/no-unused-vars, @stylistic/max-len
  public getAnnotatorYml(pipelineId: string, annotator: string, resources: object, attributes: AttributeData[]): Observable<string> {
    return of(ymlResponse);
  }

  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  public getPipelineAttributes(pipelineId: string, attributeType: string,): Observable<string[]> {
    return of(['normalized_allele', 'hg19_annotatable']);
  }

  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  public getResourceTypes(): Observable<string[]> {
    return of(['gene_set_collection', 'position_score', 'genome']);
  }

  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  public getResourcesBySearch(value: string, type: string, page?: number): Observable<ResourcePage> {
    return of(
      new ResourcePage(
        0,
        3,
        [
          new Resource(
            'hg19/scores/phyloP46_primates',
            'hg19/scores/phyloP46_primates',
            'position_score',
            0,
            'url/index.html',
            'phyloP46_primates summary'
          ),
          new Resource(
            'hg19/scores/phyloP46_vertebrates',
            'hg19/scores/phyloP46_vertebrates',
            'position_score',
            0,
            'url/index.html',
            'phyloP46_vertebrates summary'
          ),
          new Resource(
            'hg38/scores/phastCons100way',
            'hg38/scores/phastCons100way',
            'position_score',
            0,
            'url/index.html',
            'phastCons100way summary'
          ),
          new Resource(
            'hg38/scores/phastCons20way',
            'hg38/scores/phastCons20way',
            'position_score',
            0,
            'url/index.html',
            'phastCons20way summary'
          )
        ].filter(r => r.fullId.includes(value)),
        100
      )
    );
  }

  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  public getResourceAnnotators(resourceId: string): Observable<ResourceAnnotatorConfigs> {
    return of(
      new ResourceAnnotatorConfigs(
        null,
        [
          new ResourceAnnotator('effect_annotator', 'gene_models: hg19/gene_models/ccds_v201309'),
          new ResourceAnnotator('simple_effect_annotator', 'gene_models: hg19/gene_models/ccds_v201309')
        ]
      )
    );
  }

  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  public getPipelineAttributesNames(pipelineId: string): Observable<string[]> {
    return of([
      'normalized_allele',
      'dbSNP_RS',
      'CLNSIG',
      'CLNDN',
      'mpc',
      'worst_effect',
      '3\'UTR_gene_list'
    ]);
  }

  public getAggregators(): Observable<AggregatorConfig[]> {
    return of<AggregatorConfig[]>([
      { aggregatorType: 'min', parametrized: false },
      { aggregatorType: 'max', parametrized: false },
      { aggregatorType: 'join', parametrized: true, defaultParameterValue: ',' }
    ]);
  }

  /* eslint-disable @typescript-eslint/no-unused-vars, camelcase */
  public getAttributesAggregators(
    annotatorType: string,
    pipelineId: string,
    resources: object,
    selectedAttributeSources: string[]
  ): Observable<AttributeAggregatorState[]> {
    const mock: AttributeAggregatorsResponse = {
      pLI: { aggregators: ['min', 'max', 'join'], default_aggregator: 'min' },
      pLI_rank: { aggregators: ['min', 'max', 'join'], default_aggregator: 'min' },
      pLI_rank_null: null
    };

    return of(mock).pipe(
      map((configs) =>
        Object.entries(configs).map(([source, config]) => ({
          source: source,
          aggregators: config?.aggregators ?? [],
          defaultAggregator: config?.default_aggregator ?? null,
          selectedAggregator: config?.default_aggregator ?? null,
          parameterValue: null,
        }))
      )
    );
  }
  /* eslint-enable */
}
class MatDialogRefMock {
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  public close(value: boolean): void { }
}

describe('NewAnnotatorComponent', () => {
  let component: NewAnnotatorComponent;
  let fixture: ComponentFixture<NewAnnotatorComponent>;
  const mockMatDialogRef = new MatDialogRefMock();
  const pipelineEditorServiceMock = new PipelineEditorServiceMock();

  beforeEach(async() => {
    await TestBed.configureTestingModule({
      imports: [NewAnnotatorComponent],
      providers: [
        { provide: MAT_DIALOG_DATA, useValue: { pipelineId: 'pipelineId', isResourceWorkflow: false }},
        { provide: MatDialogRef, useValue: mockMatDialogRef },
        { provide: PipelineEditorService, useValue: pipelineEditorServiceMock },
        provideHttpClient(),
        provideHttpClientTesting(),
        FormBuilder
      ]
    }).compileComponents();

    fixture = TestBed.createComponent(NewAnnotatorComponent);
    component = fixture.componentInstance;

    const mockContainer = document.createElement('div');

    Object.defineProperty(component, 'loadPageIndicator', {
      get: () => ({ nativeElement: {
        closest: vi.fn().mockReturnValue(mockContainer)
      } }),
      set: () => {},
      configurable: true
    });

    // eslint-disable-next-line vitest/prefer-spy-on -- jsdom has no IntersectionObserver for vi.spyOn to wrap
    window.IntersectionObserver = vi.fn();

    vi.spyOn(window, 'IntersectionObserver').mockImplementation(function() {
      return {
        observe: vi.fn(),
        disconnect: vi.fn(),
        unobserve: vi.fn(),
        root: null,
        rootMargin: '',
        thresholds: [],
        scrollMargin: '',
        takeRecords: vi.fn()
      };
    });

    fixture.detectChanges(); //triggers ngAfterViewInit
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('should create', () => {
    expect(component).toBeTruthy();
  });

  it('should normalize strings', () => {
    expect(component.normalizeString('aaaa     ')).toBe('aaaa');
    expect(component.normalizeString('   aaaa     ')).toBe('aaaa');
    expect(component.normalizeString(null)).toBe('');
  });

  it('should get annotator types on component initialization', () => {
    component.ngOnInit();
    expect(component.annotatorTypes).toStrictEqual(
      ['effect_annotator', 'gene_set_annotator', 'liftover_annotator']
    );
    expect(component.filteredAnnotatorTypes).toStrictEqual(
      ['effect_annotator', 'gene_set_annotator', 'liftover_annotator']
    );
    expect(component.annotatorStep).toBeDefined();
  });

  it('should get resources of an annotator', () => {
    component.requestResources();
    expect(component.annotatorConfig).toStrictEqual(annotatorConfigMock);
    expect(component.filteredResourceValues).toStrictEqual(
      new Map<string, string[]>([
        [
          'gene_models',
          [
            'hg19/gene_models/refGene_v20190211',
            'hg38/gene_models/GENCODE/34/basic/ALL',
            'hg38/gene_models/GENCODE/34/basic/CHR'
          ]
        ],
        [
          'genome',
          ['hg38/genomes/GRCh38.p14', 't2t/genomes/t2t-chm13v2.0']
        ],
        [
          'input_annotatable',
          ['normalized_allele', 'hg19_annotatable']
        ]
      ]));
    expect(component.configurationStep).toBeDefined();
  });

  it('should get resources of an annotator and set default values', () => {
    component.resourceAnnotators = new ResourceAnnotatorConfigs(
      null,
      [
        new ResourceAnnotator('effect_annotator', 'gene_models: hg19/gene_models/ccds_v201309'),
        new ResourceAnnotator('simple_effect_annotator', 'gene_models: hg19/gene_models/ccds_v201309')
      ]
    );
    component.annotatorStep.setControl('annotator', new FormControl('effect_annotator'));
    component.requestResources();
    expect(component.annotatorConfig).toStrictEqual(annotatorConfigMock);
    expect(component.filteredResourceValues).toStrictEqual(
      new Map<string, string[]>([
        [
          'gene_models',
          [
            'hg19/gene_models/refGene_v20190211',
            'hg38/gene_models/GENCODE/34/basic/ALL',
            'hg38/gene_models/GENCODE/34/basic/CHR'
          ]
        ],
        [
          'genome',
          ['hg38/genomes/GRCh38.p14', 't2t/genomes/t2t-chm13v2.0']
        ],
        [
          'input_annotatable',
          ['normalized_allele', 'hg19_annotatable']
        ]
      ]));
    expect(component.configurationStep).toBeDefined();
    expect(component.configurationStep.get('gene_models').value).toBe('hg19/gene_models/ccds_v201309');
    expect(component.configurationStep.get('genome').value).toBe('');
    expect(component.configurationStep.get('input_annotatable').value).toBe('');
  });

  it('should set default value of input gene list', () => {
    vi.spyOn(pipelineEditorServiceMock, 'getAnnotatorConfig').mockReturnValueOnce(of(
      new AnnotatorConfig(
        'gene_score_annotator',
        'annotatorUrl',
        [
          new AnnotatorConfigResource(
            'resource_id',
            'resource',
            'gene_score',
            'hg19/gene_models/ccds_v201309',
            [
              'gene_properties/gene_scores/LGD',
              'gene_properties/gene_scores/Satterstrom_Buxbaum_Cell_2020',
              'hg38/enrichment/ur_synonymous_SFARI_SSC_WES_CSHL_liftover',
            ],
            false,
            ''
          ),
          new AnnotatorConfigResource(
            'input_gene_list',
            'attribute',
            'gene_list',
            '',
            ['gene_list'],
            false,
            ''
          ),
          new AnnotatorConfigResource(
            'input_annotatable',
            'attribute',
            '',
            '',
            ['normalized_allele', 'hg19_annotatable'],
            true,
            'annotatable'
          )
        ]
      )
    ));
    vi.spyOn(pipelineEditorServiceMock, 'getPipelineAttributes').mockReturnValueOnce(of(['gene_list']));
    component.requestResources();
    expect(component.configurationStep.get('input_gene_list').value).toBe('gene_list');
  });

  it('should get attributes', () => {
    component.configurationStep.setControl('resource_id', new FormControl('gene_properties/gene_scores/RVIS'));
    component.configurationStep.setControl('input_annotatable', new FormControl(null));
    component.annotatorStep.setControl('annotator', new FormControl('gene_set_annotator'));
    const getAttributesSpy = vi.spyOn(pipelineEditorServiceMock, 'getAttributes');
    const nextStepSpy = vi.spyOn(component.stepper, 'next');

    component.requestAttributes();
    expect(getAttributesSpy).toHaveBeenCalledWith(
      'pipelineId',
      'gene_set_annotator',
      // eslint-disable-next-line camelcase
      { resource_id: 'gene_properties/gene_scores/RVIS' },
      undefined,
      0
    );
    expect(component.attributePage).toStrictEqual(attributePageMock);
    expect(component.selectedAttributes).toStrictEqual([attributesMock[0], attributesMock[2]]);
    expect(component.filteredAttributes).toStrictEqual(attributesMock);
    expect(nextStepSpy).toHaveBeenCalledWith();
  });

  it('should get final yaml text', () => {
    component.configurationStep.setControl('resource_id', new FormControl('gene_properties/gene_scores/RVIS'));
    component.configurationStep.setControl('input_annotatable', new FormControl(null));
    component.annotatorStep.setControl('annotator', new FormControl('gene_set_annotator'));
    const getAnnotatorYmlSpy = vi.spyOn(pipelineEditorServiceMock, 'getAnnotatorYml');
    const closeModalSpy = vi.spyOn(mockMatDialogRef, 'close');
    component.annotatorAttributes = [{
      source: 'mpc',
      name: 'mpc',
      type: 'string',
      internal: false,
      aggregators: ['min', 'max'],
      defaultAggregator: 'min',
      selectedAggregator: 'min',
      parameterValue: null,
    }];

    component.onFinish();
    expect(getAnnotatorYmlSpy).toHaveBeenCalledWith(
      'pipelineId',
      'gene_set_annotator',
      // eslint-disable-next-line camelcase
      { resource_id: 'gene_properties/gene_scores/RVIS' },
      component.annotatorAttributes,
    );

    expect(closeModalSpy).toHaveBeenCalledWith('\n' + ymlResponse);
  });

  it('should clear annotator value in form', () => {
    component.annotatorStep.setControl('annotator', new FormControl('gene_set_annotator'));
    component.clearAnnotator();
    expect(component.annotatorStep.get('annotator').value).toBeNull();
  });

  it('should clear resource value in form', () => {
    component.configurationStep.setControl('resource_id', new FormControl('gene_properties/gene_scores/RVIS'));
    component.clearResource('resource_id');
    expect(component.configurationStep.get('resource_id').value).toBeNull();
  });

  it('should toggle internal value of attribute', () => {
    const attribute = new AttributeData('attribute', 'string', 'source1', false, true, 'desc');
    component.selectedAttributes = [attribute];
    component.toggleAttributeInternal(attribute);
    expect(component.selectedAttributes[0].internal).toBe(true);
  });

  it('should change annotator input value and filter dropdown content', () => {
    component.annotatorTypes = ['effect_annotator', 'liftover_annotator', 'gene_set_annotator'];
    component.filteredAnnotatorTypes = ['effect_annotator', 'liftover_annotator', 'gene_set_annotator'];
    component.annotatorStep.get('annotator').setValue('LiFt  ');
    expect(component.filteredAnnotatorTypes).toStrictEqual(['liftover_annotator']);
  });

  it('should change annotator input value to invalid one and set error', () => {
    component.annotatorTypes = ['effect_annotator', 'liftover_annotator', 'gene_set_annotator'];
    component.filteredAnnotatorTypes = ['effect_annotator', 'liftover_annotator', 'gene_set_annotator'];
    component.annotatorStep.get('annotator').setValue('ewew');
    expect(component.filteredAnnotatorTypes).toStrictEqual([]);
    expect(component.annotatorStep.get('annotator').errors).toStrictEqual({invalidOption: true});
  });

  it('should change resource input value and filter dropdown content', () => {
    component.requestResources(); // trigger setup of resource form controls and filtering
    component.configurationStep.get('gene_models').setValue('code');

    expect(component.filteredResourceValues.get('gene_models')).toStrictEqual(
      ['hg38/gene_models/GENCODE/34/basic/ALL', 'hg38/gene_models/GENCODE/34/basic/CHR']
    );
    expect(component.configurationStep.get('gene_models').errors).toBeNull();
  });

  it('should change resource input value to invalid one and set error', () => {
    component.requestResources(); // trigger setup of resource form controls and filtering
    component.configurationStep.get('gene_models').setValue('ewew');

    expect(component.filteredResourceValues.get('gene_models')).toStrictEqual([]);
    expect(component.configurationStep.get('gene_models').errors).toStrictEqual({invalidOption: true});
  });

  it('should store attribute names which already exists in config', () => {
    component.requestAttributes();
    expect(component.existingAttributeNames).toStrictEqual(new Set([
      'normalized_allele',
      'dbSNP_RS',
      'CLNSIG',
      'CLNDN',
      'mpc',
      'worst_effect',
      '3\'UTR_gene_list'
    ]));
  });

  it('should disable finish button if there is selected attribute with duplicate name', () => {
    component.requestAttributes();
    component.validateAttributes();
    expect(component.areAttributesValid).toBe(false);
  });

  it('should not disable finish button if there is unselected attribute with exisitng name', () => {
    component.requestAttributes();
    component.selectedAttributes = [
      new AttributeData(
        'effect_details',
        'bool',
        'effect_details',
        false,
        true,
        'Effect details for each affected transcript'
      )
    ];
    component.validateAttributes();
    expect(component.existingAttributeNames).toStrictEqual(new Set([
      'normalized_allele',
      'dbSNP_RS',
      'CLNSIG',
      'CLNDN',
      'mpc',
      'worst_effect',
      '3\'UTR_gene_list'
    ]));
    expect(component.areAttributesValid).toBe(true);
  });

  it('should select attribute and remove it from dropdown content', () => {
    component.requestAttributes();
    component.selectedAttributes = [attributesMock[1], attributesMock[2]];
    component.onSelectAttribute(attributesMock[0]);
    expect(component.selectedAttributes).toStrictEqual([attributesMock[1], attributesMock[2], attributesMock[0]]);
    expect(component.filteredAttributes).toStrictEqual(attributesMock);
  });

  it('should be able to select already selected attribute', () => {
    component.requestAttributes();
    component.selectedAttributes = [attributesMock[1], attributesMock[2]];
    component.areAttributesValid = true;
    component.onSelectAttribute(attributesMock[1]);
    expect(component.selectedAttributes).toStrictEqual([attributesMock[1], attributesMock[2], attributesMock[1]]);
    expect(component.areAttributesValid).toBe(false);
  });

  it('should select attribute, clean input and validate attributes', () => {
    component.requestAttributes();
    component.selectedAttributes = [attributesMock[1], attributesMock[2]];
    component.attributeStep.setControl(
      'attribute',
      new FormControl('mpc - Missense badness, PolyPhen-2, and Constraint.')
    );
    component.onSelectAttribute(attributesMock[0]);
    expect(component.attributeStep.get('attribute').value).toBeNull();
    expect(component.areAttributesValid).toBe(false);
  });

  it('should remove selected attribute, validate attributes and request attributes', () => {
    component.requestAttributes();
    component.selectedAttributes = attributesMock;

    component.removeSelectedAttribute(attributesMock[1]);
    expect(component.selectedAttributes).toStrictEqual([attributesMock[0], attributesMock[2]]);
    expect(component.filteredAttributes).toStrictEqual(attributesMock);
  });

  it('should trigger search request for attributes', () => {
    vi.useFakeTimers();
    component.configurationStep.setControl('gene_models', new FormControl('hg38/gene_models/GENCODE/48'));
    component.annotatorStep.setControl('annotator', new FormControl('effect_annotator'));
    const getAttributesSpy = vi.spyOn(pipelineEditorServiceMock, 'getAttributes');

    component.requestAttributes();

    component.selectedAttributes = [
      new AttributeData(
        '3\'UTR_gene_list', 'object',
        '3\'UTR_gene_list',
        false,
        false,
        'List of all 3\'UTR genes'
      ),
      new AttributeData(
        'worst_effect',
        'string',
        'worst_effect',
        false,
        false,
        'Worst effect accross all transcripts.'
      ),
    ];

    getAttributesSpy.mockReturnValueOnce(of(new AttributePage([
      new AttributeData('3\'UTR_gene_list', 'object', '3\'UTR_gene_list', false, true, 'List of all 3\'UTR genes'),
      new AttributeData('5\'UTR_gene_list', 'object', '5\'UTR_gene_list', false, true, 'List of all 5\'UTR genes'),
    ], 0, 10, 1500)));

    component.attributeStep.get('attribute').setValue('UTR');

    vi.advanceTimersByTime(400); // Wait for debounceTime

    expect(getAttributesSpy).toHaveBeenCalledWith(
      'pipelineId',
      'effect_annotator',
      // eslint-disable-next-line camelcase
      { gene_models: 'hg38/gene_models/GENCODE/48' },
      'UTR',
      0
    );

    expect(component.filteredAttributes).toStrictEqual([
      new AttributeData('3\'UTR_gene_list', 'object', '3\'UTR_gene_list', false, true, 'List of all 3\'UTR genes'),
      new AttributeData('5\'UTR_gene_list', 'object', '5\'UTR_gene_list', false, true, 'List of all 5\'UTR genes'),
    ]);
    vi.useRealTimers();
  });

  it('should clear attribute input and reset attributes', () => {
    component.configurationStep.setControl('gene_models', new FormControl('hg38/gene_models/GENCODE/48'));
    component.annotatorStep.setControl('annotator', new FormControl('effect_annotator'));
    const getAttributesSpy = vi.spyOn(pipelineEditorServiceMock, 'getAttributes');
    component.requestAttributes();

    component.attributePage = new AttributePage(
      [
        new AttributeData('attr1', 'string', 'source1', true, true, 'desc1'),
        new AttributeData('attr1', 'string', 'source1', true, true, 'desc1'),
      ],
      0,
      1,
      2
    );

    component.attributeStep.get('attribute').setValue('mpc');

    component.selectedAttributes = [attributesMock[0]];
    component.clearAttributeInput();

    expect(component.attributeStep.get('attribute').value).toBeNull();
    expect(getAttributesSpy).toHaveBeenCalledWith(
      'pipelineId',
      'effect_annotator',
      // eslint-disable-next-line camelcase
      { gene_models: 'hg38/gene_models/GENCODE/48' },
      undefined,
      0
    );
    expect(component.attributePage).toStrictEqual(attributePageMock);
    expect(component.filteredAttributes).toStrictEqual(attributesMock);
  });

  it('should trim the new name of a selected attribute', () => {
    const attribute = new AttributeData('name', 'str', 'source', true, false, 'desc');
    component.selectedAttributes = [attribute];
    component.onAttributeNameChange(attribute, ' newName      ');
    expect(attribute.name).toBe('newName');
    expect(component.isAttributeValid(attribute)).toBe(true);
    expect(component.areAttributesValid).toBe(true);
  });

  it('should change name of a selected attribute', () => {
    const attribute = new AttributeData('name', 'str', 'source', true, false, 'desc');
    vi.spyOn(component, 'clearAttributeInput').mockImplementation(() => undefined);
    component.onSelectAttribute(attribute);
    component.onSelectAttribute(attribute);
    expect(component.selectedAttributes[0].name).toBe('name');
    expect(component.selectedAttributes[1].name).toBe('name');
    expect(component.isAttributeValid(component.selectedAttributes[0])).toBe(false);
    expect(component.isAttributeValid(component.selectedAttributes[1])).toBe(false);
    expect(component.areAttributesValid).toBe(false);

    component.onAttributeNameChange(component.selectedAttributes[0], ' newName      ');
    expect(component.selectedAttributes[0].name).toBe('newName');
    expect(component.selectedAttributes[1].name).toBe('name');
    expect(component.isAttributeValid(component.selectedAttributes[0])).toBe(true);
    expect(component.isAttributeValid(component.selectedAttributes[1])).toBe(true);
    expect(component.areAttributesValid).toBe(true);
  });

  it('should change name of a selected attribute to exisitng in config name', () => {
    const attribute = new AttributeData('name', 'str', 'source', true, false, 'desc');
    component.selectedAttributes = [attribute];
    component.existingAttributeNames = new Set(['hg19_annotatable']);
    component.onAttributeNameChange(attribute, ' hg19_annotatable      ');
    expect(attribute.name).toBe('hg19_annotatable');
    expect(component.isAttributeValid(attribute)).toBe(false);
    expect(component.areAttributesValid).toBe(false);
  });

  it('should change name of a selected attribute to exisitng in selected attributes name', () => {
    const attribute = new AttributeData('name', 'str', 'source', true, false, 'desc');
    component.selectedAttributes = [
      attribute,
      new AttributeData('hg19_annotatable', 'str', 'liftover_annotatable', true, false, 'desc')
    ];
    component.onAttributeNameChange(attribute, ' hg19_annotatable      ');
    expect(attribute.name).toBe('hg19_annotatable');
    expect(component.isAttributeValid(attribute)).toBe(false);
    expect(component.areAttributesValid).toBe(false);
  });

  describe('selectAllAttributes', () => {
    beforeEach(() => {
      component.configurationStep.setControl('resource_id', new FormControl('gene_properties/gene_scores/RVIS'));
      component.configurationStep.setControl('input_annotatable', new FormControl(null));
      component.annotatorStep.setControl('annotator', new FormControl('gene_set_annotator'));
      component.requestAttributes();
    });

    it('should show warning and not select when totalAttributes > 1001', () => {
      component.attributePage = new AttributePage(attributesMock, 0, 10, 1002);
      component.filteredAttributes = [...attributesMock];
      component.selectedAttributes = [];

      component.selectAllAttributes();

      expect(component.displayWarningMessage).toBe(true);
      expect(component.selectedAttributes).toStrictEqual([]);
    });

    it('should select all from filteredAttributes when all pages are already loaded', () => {
      component.attributePage = new AttributePage(attributesMock, 0, 1, 3);
      component.filteredAttributes = [...attributesMock];

      component.selectAllAttributes();

      expect(component.displayWarningMessage).toBe(false);
      expect(component.selectedAttributes).toStrictEqual(attributesMock);
    });

    it('should fetch remaining pages and select all attributes', () => {
      const page2Attributes = [
        new AttributeData('attr3', 'string', 'source3', false, true, 'desc3'),
      ];
      const page2Mock = new AttributePage(page2Attributes, 1, 2, 4);
      const page1Attributes = [...attributesMock];

      component.attributePage = new AttributePage(page1Attributes, 0, 2, 4);
      component.filteredAttributes = [...page1Attributes];

      const getAttributesSpy = vi.spyOn(pipelineEditorServiceMock, 'getAttributes')
        .mockReturnValueOnce(of(page2Mock));

      component.selectAllAttributes();

      expect(getAttributesSpy).toHaveBeenCalledWith(
        'pipelineId',
        'gene_set_annotator',
        // eslint-disable-next-line camelcase
        { resource_id: 'gene_properties/gene_scores/RVIS' },
        undefined,
        1
      );
      expect(component.filteredAttributes).toStrictEqual([...page1Attributes, ...page2Attributes]);
      expect(component.selectedAttributes).toStrictEqual([...page1Attributes, ...page2Attributes]);
      expect(component.attributePage).toStrictEqual(
        new AttributePage([...page1Attributes, ...page2Attributes], 1, 2, 4)
      );
    });

    it('should fetch multiple remaining pages via forkJoin', () => {
      const page2Attrs = [new AttributeData('attr3', 'string', 'src3', false, true, 'desc3')];
      const page3Attrs = [new AttributeData('attr4', 'string', 'src4', false, true, 'desc4')];
      const page2Mock = new AttributePage(page2Attrs, 1, 3, 5);
      const page3Mock = new AttributePage(page3Attrs, 2, 3, 5);
      const page1Attributes = [...attributesMock];

      component.attributePage = new AttributePage(page1Attributes, 0, 3, 5);
      component.filteredAttributes = [...page1Attributes];

      const getAttributesSpy = vi.spyOn(pipelineEditorServiceMock, 'getAttributes')
        .mockReturnValueOnce(of(page2Mock))
        .mockReturnValueOnce(of(page3Mock));
      getAttributesSpy.mockClear();

      component.selectAllAttributes();

      expect(getAttributesSpy).toHaveBeenCalledTimes(2);
      expect(getAttributesSpy).toHaveBeenCalledWith(
        'pipelineId',
        'gene_set_annotator',
        // eslint-disable-next-line camelcase
        { resource_id: 'gene_properties/gene_scores/RVIS' },
        undefined,
        1
      );
      expect(getAttributesSpy).toHaveBeenCalledWith(
        'pipelineId',
        'gene_set_annotator',
        // eslint-disable-next-line camelcase
        { resource_id: 'gene_properties/gene_scores/RVIS' },
        undefined,
        2
      );
      expect(component.filteredAttributes).toStrictEqual([
        ...page1Attributes, ...page2Attrs, ...page3Attrs
      ]);
      expect(component.selectedAttributes).toStrictEqual([
        ...page1Attributes, ...page2Attrs, ...page3Attrs
      ]);
      expect(component.attributePage).toStrictEqual(
        new AttributePage([...page1Attributes, ...page2Attrs, ...page3Attrs], 2, 3, 5)
      );
    });

    it('should clear displayWarningMessage when pages were fetched after a previous warning', () => {
      component.attributePage = new AttributePage(attributesMock, 0, 1, 3);
      component.filteredAttributes = [...attributesMock];
      component.displayWarningMessage = true;

      component.selectAllAttributes();

      expect(component.displayWarningMessage).toBe(false);
    });

    // eslint-disable-next-line @stylistic/max-len
    it('should have only the one picked attribute selected after: select all → remove all → pick one from dropdown', () => {
      component.selectAllAttributes();
      expect(component.selectedAttributes).toHaveLength(attributesMock.length);

      component.removeAllSelectedAttributes();
      expect(component.selectedAttributes).toHaveLength(0);

      // simulate mat-autocomplete: sets FormControl value to the selected object, then fires (optionSelected)
      component.attributeStep.get('attribute').setValue(attributesMock[1].name);
      component.onSelectAttribute(attributesMock[1]);

      expect(component.selectedAttributes).toStrictEqual([attributesMock[1]]);
    });
  });

  it('should set errorMessage when requestAttributes fails', () => {
    vi.spyOn(pipelineEditorServiceMock, 'getAttributes').mockReturnValueOnce(
      throwError(() => new Error('attr error'))
    );
    component.annotatorStep.setControl('annotator', new FormControl('gene_set_annotator'));
    component.requestAttributes();
    expect(component.errorMessage).toBe('attr error');
  });

  describe('invalid-field highlight on the configuration step', () => {
    // A fragment-score config: one picker, three free-text (string) fields.
    // `min_region_overlap_fraction` is a string field the UI never named
    // anywhere -- the highlight must come from the field's type, not from a
    // list of keys kept in the template (gain#1164).
    const fragmentScoreConfigMock = new AnnotatorConfig(
      'fragment_score_annotator',
      'annotatorUrl',
      [
        new AnnotatorConfigResource('resource_id', 'resource', 'fragment_score', '', ['hg38/fragments/a'], false, ''),
        new AnnotatorConfigResource('fragment_filter', 'string', '', '', [], true, ''),
        new AnnotatorConfigResource('min_region_overlap_fraction', 'string', '', '', [], true, ''),
        new AnnotatorConfigResource('min_fragment_overlap_fraction', 'string', '', '', [], true, ''),
      ]
    );

    const renderConfigurationStep = (): void => {
      vi.spyOn(pipelineEditorServiceMock, 'getAnnotatorConfig').mockReturnValueOnce(of(fragmentScoreConfigMock));
      // The stepper is linear: step 2 only renders once the annotator control
      // is valid, and validity needs a type the mocked getAnnotators() offers.
      component.annotatorStep.get('annotator').setValue('effect_annotator');
      component.requestResources();
      fixture.detectChanges();
    };

    const host = (): HTMLElement => fixture.nativeElement as HTMLElement;

    const stringInputs = (): HTMLInputElement[] =>
      Array.from(host().querySelectorAll<HTMLInputElement>('input.resource-field'));

    it('should highlight a string field the template never names once the error banner is set', () => {
      renderConfigurationStep();

      component.errorMessage = 'Invalid annotator configuration: min_region_overlap_fraction: 1.5';
      fixture.detectChanges();

      const input = host().querySelector<HTMLInputElement>('#min_region_overlap_fraction-input');
      expect(input).not.toBeNull();
      expect(input.classList.contains('invalid-field')).toBe(true);
    });

    it('should highlight every string field, fragment_filter included, once the error banner is set', () => {
      renderConfigurationStep();

      component.errorMessage = 'Invalid annotator configuration: Error parsing fragment_filter';
      fixture.detectChanges();

      const highlighted = stringInputs().filter(i => i.classList.contains('invalid-field')).map(i => i.id);
      expect(highlighted).toStrictEqual([
        'fragment_filter-input', 'min_region_overlap_fraction-input', 'min_fragment_overlap_fraction-input'
      ]);
    });

    it('should highlight nothing while the error banner is empty', () => {
      renderConfigurationStep();

      const inputs = stringInputs();
      expect(inputs).toHaveLength(3);
      expect(inputs.filter(i => i.classList.contains('invalid-field'))).toStrictEqual([]);
    });
  });

  it('should set errorMessage when getAnnotatorYml fails in onFinish', () => {
    vi.spyOn(pipelineEditorServiceMock, 'getAnnotatorYml').mockReturnValueOnce(
      throwError(() => new Error('yml error'))
    );
    component.configurationStep.setControl('resource_id', new FormControl('gene_properties/gene_scores/RVIS'));
    component.annotatorStep.setControl('annotator', new FormControl('gene_set_annotator'));
    component.selectedAttributes = [];
    component.onFinish();
    expect(component.errorMessage).toBe('yml error');
  });

  it('should append more attributes when loading next attribute page', () => {
    component.requestAttributes();
    component.attributePage = new AttributePage(attributesMock, 0, 3, 9);
    component.filteredAttributes = [...attributesMock];
    const extraAttr = new AttributeData('extra', 'string', 'src', false, false, 'desc');
    vi.spyOn(pipelineEditorServiceMock, 'getAttributes').mockReturnValueOnce(
      of(new AttributePage([extraAttr], 1, 3, 9))
    );
    component['loadMoreAttributes']();
    expect(component.filteredAttributes).toStrictEqual([...attributesMock, extraAttr]);
    expect(component.isAttributeLoading).toBe(false);
  });

  it('should set isAttributeLoading to false when loadMoreAttributes fails', () => {
    component.requestAttributes();
    component.attributePage = new AttributePage(attributesMock, 0, 3, 9);
    vi.spyOn(pipelineEditorServiceMock, 'getAttributes').mockReturnValueOnce(
      throwError(() => new Error('error'))
    );
    component.isAttributeLoading = true;
    component['loadMoreAttributes']();
    expect(component.isAttributeLoading).toBe(false);
  });

  it('should load more attributes when the attribute panel is scrolled near the bottom', () => {
    component.attributePage = new AttributePage(attributesMock, 0, 3, 9);
    component.isAttributeLoading = false;
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const loadMoreSpy = vi.spyOn(component as any, 'loadMoreAttributes').mockImplementation(() => undefined);
    component['onAttributePanelScroll'](
      { scrollTop: 100, clientHeight: 100, scrollHeight: 200 } as HTMLElement
    );
    expect(loadMoreSpy).toHaveBeenCalledTimes(1);
  });

  it('should not load more attributes when the panel is far from the bottom', () => {
    component.attributePage = new AttributePage(attributesMock, 0, 3, 9);
    component.isAttributeLoading = false;
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const loadMoreSpy = vi.spyOn(component as any, 'loadMoreAttributes').mockImplementation(() => undefined);
    component['onAttributePanelScroll'](
      { scrollTop: 0, clientHeight: 100, scrollHeight: 1000 } as HTMLElement
    );
    expect(loadMoreSpy).not.toHaveBeenCalled();
  });

  it('should detach the attribute-panel scroll handler', () => {
    const removeEventListener = vi.fn();
    component['attributePanelScrollHandler'] = (): void => undefined;
    component['attributePanel'] = { removeEventListener: removeEventListener } as unknown as HTMLElement;
    component['removeAttributePanelScrollHandler']();
    expect(removeEventListener).toHaveBeenCalledWith('scroll', expect.any(Function));
    expect(component['attributePanelScrollHandler']).toBeNull();
    expect(component['attributePanel']).toBeNull();
  });

  it('should be a no-op when there is no attribute-panel scroll handler to detach', () => {
    component['attributePanelScrollHandler'] = null;
    expect(() => component['removeAttributePanelScrollHandler']()).not.toThrow();
  });

  it('should build annotator attributes from aggregator response', () => {
    component.annotatorStep.setControl('annotator', new FormControl('gene_set_annotator'));
    component.attributePage = attributePageMock;
    component.selectedAttributes = [attributesMock[0], attributesMock[1]];

    vi.spyOn(pipelineEditorServiceMock, 'getAttributesAggregators').mockReturnValueOnce(
      of([
        {
          source: 'mpc',
          aggregators: ['min', 'max', 'join'],
          defaultAggregator: 'min',
          selectedAggregator: 'min',
          parameterValue: null
        },
        {
          source: 'effect_details',
          aggregators: [],
          defaultAggregator: null,
          selectedAggregator: null,
          parameterValue: null
        },
      ])
    );

    component.requestAttributeAggregators();

    expect(component.annotatorAttributes).toHaveLength(2);
    const aggregatable = component.annotatorAttributes.find(a => a.source === 'mpc');
    expect(aggregatable.aggregators).toStrictEqual(['min', 'max', 'join']);
    expect(aggregatable.defaultAggregator).toBe('min');
    expect(aggregatable.selectedAggregator).toBe('min');
    const nonAggregatable = component.annotatorAttributes.find(a => a.source === 'effect_details');
    expect(nonAggregatable.aggregators).toStrictEqual([]);
    expect(nonAggregatable.defaultAggregator).toBeNull();
  });

  it('should set selectedAggregator and clear parameterValue for non-parametrized aggregator', () => {
    component.annotatorAttributes = [{
      source: 'mpc',
      name: 'mpc',
      type: 'string',
      internal: false,
      aggregators: ['min', 'max', 'join'],
      defaultAggregator: 'min',
      selectedAggregator: 'join',
      parameterValue: ': ',
    }];

    component.onSelectAggregator('mpc', 'max');

    expect(component.annotatorAttributes[0].selectedAggregator).toBe('max');
    expect(component.annotatorAttributes[0].parameterValue).toBeNull();
  });

  it('should set selectedAggregator and initialize parameterValue for parametrized aggregator', () => {
    component.annotatorAttributes = [{
      source: 'mpc',
      name: 'mpc',
      type: 'string',
      internal: false,
      aggregators: ['min', 'max', 'join'],
      defaultAggregator: 'min',
      selectedAggregator: 'min',
      parameterValue: null,
    }];

    component.onSelectAggregator('mpc', 'join');

    expect(component.annotatorAttributes[0].selectedAggregator).toBe('join');
    expect(component.annotatorAttributes[0].parameterValue).toBe(',');
  });

  it('should do nothing when onSelectAggregator is called with unknown name', () => {
    component.annotatorAttributes = [];
    component.onSelectAggregator('nonexistent', 'min');
    expect(component.annotatorAttributes).toHaveLength(0);
  });
});

describe('Annotator created by resource', () => {
  let component: NewAnnotatorComponent;
  let fixture: ComponentFixture<NewAnnotatorComponent>;
  const mockMatDialogRef = new MatDialogRefMock();
  const pipelineEditorServiceMock = new PipelineEditorServiceMock();
  let mockObserverCallback: IntersectionObserverCallback;

  beforeEach(async() => {
    await TestBed.configureTestingModule({
      imports: [NewAnnotatorComponent],
      providers: [
        { provide: MAT_DIALOG_DATA, useValue: { pipelineId: 'pipelineId', isResourceWorkflow: true }},
        { provide: MatDialogRef, useValue: mockMatDialogRef },
        { provide: PipelineEditorService, useValue: pipelineEditorServiceMock },
        provideHttpClient(),
        provideHttpClientTesting(),
        FormBuilder
      ]
    }).compileComponents();

    fixture = TestBed.createComponent(NewAnnotatorComponent);
    component = fixture.componentInstance;

    const mockContainer = document.createElement('div');
    Object.defineProperty(component, 'loadPageIndicator', {
      get: () => ({ nativeElement: {
        closest: vi.fn().mockReturnValue(mockContainer)
      } }),
      set: () => {},
      configurable: true
    });

    // eslint-disable-next-line vitest/prefer-spy-on -- jsdom has no IntersectionObserver for vi.spyOn to wrap
    window.IntersectionObserver = vi.fn();

    vi.spyOn(window, 'IntersectionObserver').mockImplementation(function(cb: IntersectionObserverCallback) {
      mockObserverCallback = cb;
      return {
        observe: vi.fn(),
        disconnect: vi.fn(),
        unobserve: vi.fn(),
        root: null,
        rootMargin: '',
        thresholds: [],
        scrollMargin: '',
        takeRecords: vi.fn()
      };
    });

    component.resourcePage = new ResourcePage(
      0,
      3,
      [
        new Resource(
          'hg19/scores/phyloP46_primates',
          'hg19/scores/phyloP46_primates',
          'position_score',
          0,
          'url',
          'phyloP46_primates summary'
        ),
        new Resource(
          'hg19/scores/phyloP46_vertebrates',
          'hg19/scores/phyloP46_vertebrates',
          'position_score',
          0,
          'url',
          'phyloP46_vertebrates summary'
        ),
        new Resource(
          'hg38/scores/phastCons100way',
          'hg38/scores/phastCons100way',
          'position_score',
          0,
          'url',
          'phastCons100way summary'
        ),
        new Resource(
          'hg38/scores/phastCons20way',
          'hg38/scores/phastCons20way',
          'position_score',
          0,
          'url',
          'phastCons20way summary'
        )
      ],
      100
    );
    fixture.detectChanges(); //triggers ngAfterViewInit
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('should create', () => {
    expect(component).toBeTruthy();
  });

  it('should get resource types on component initialization and set default', () => {
    expect(component.resourceTypes).toStrictEqual(['All', 'gene_set_collection', 'genome', 'position_score']);
    expect(component.selectedResourceType).toBe('All');
  });

  it('should trigger search on resource type change', () => {
    const searchSpy = vi.spyOn(pipelineEditorServiceMock, 'getResourcesBySearch');
    component.resourceStep.get('resourceId').setValue('hg', { emitEvent: true });
    component.resourceStep.get('resourceType').setValue('genome', { emitEvent: true });

    expect(searchSpy).toHaveBeenCalledWith('hg', 'genome');
    expect(component.resourcePage.resources).toStrictEqual([
      new Resource(
        'hg19/scores/phyloP46_primates',
        'hg19/scores/phyloP46_primates',
        'position_score',
        0,
        'url/index.html',
        'phyloP46_primates summary'
      ),
      new Resource(
        'hg19/scores/phyloP46_vertebrates',
        'hg19/scores/phyloP46_vertebrates',
        'position_score',
        0,
        'url/index.html',
        'phyloP46_vertebrates summary'
      ),
      new Resource(
        'hg38/scores/phastCons100way',
        'hg38/scores/phastCons100way',
        'position_score',
        0,
        'url/index.html',
        'phastCons100way summary'
      ),
      new Resource(
        'hg38/scores/phastCons20way',
        'hg38/scores/phastCons20way',
        'position_score',
        0,
        'url/index.html',
        'phastCons20way summary'
      )
    ]);
  });

  it('should trigger search on resource input change', () => {
    vi.useFakeTimers();
    const searchSpy = vi.spyOn(pipelineEditorServiceMock, 'getResourcesBySearch');
    component.resourceStep.get('resourceId').setValue('hg38  ', { emitEvent: true });
    component.selectedResourceType = 'gene_set_collection';
    vi.advanceTimersByTime(400);
    expect(searchSpy).toHaveBeenCalledWith('hg38', 'gene_set_collection');
    expect(component.resourcePage.resources).toStrictEqual([
      new Resource('hg38/scores/phastCons100way',
        'hg38/scores/phastCons100way',
        'position_score',
        0,
        'url/index.html',
        'phastCons100way summary'
      ),
      new Resource('hg38/scores/phastCons20way',
        'hg38/scores/phastCons20way',
        'position_score',
        0,
        'url/index.html',
        'phastCons20way summary'
      ),
    ]);
    vi.useRealTimers();
  });

  it('should selet resource and get annotators', () => {
    vi.useFakeTimers();
    vi.clearAllMocks(); // clear search method calls from previous tests
    const getAnnotatorsSpy = vi.spyOn(pipelineEditorServiceMock, 'getResourceAnnotators');
    component.selectResource('hg38/scores/phastCons20way');
    expect(component.resourceStep.get('resourceId').value).toBe('hg38/scores/phastCons20way');
    expect(getAnnotatorsSpy).toHaveBeenCalledWith('hg38/scores/phastCons20way');
    vi.useRealTimers();
  });

  it('should not trigger resource search when the search value has not changed', () => {
    vi.useFakeTimers();
    vi.clearAllMocks(); // clear search method calls from previous tests
    const searchSpy = vi.spyOn(pipelineEditorServiceMock, 'getResourcesBySearch');
    component.resourceStep.get('resourceId').setValue('hg38  ', { emitEvent: true });
    vi.advanceTimersByTime(400);
    expect(searchSpy).toHaveBeenCalledTimes(1);
    component.resourceStep.get('resourceId').setValue('hg38', { emitEvent: true });
    vi.advanceTimersByTime(400);
    expect(searchSpy).toHaveBeenCalledTimes(1);
    vi.useRealTimers();
  });

  it('should set default annotator', () => {
    vi.clearAllMocks(); // clear search method calls from previous tests
    component.resourceStep.get('resourceId').setValue('gene_models');
    vi.spyOn(pipelineEditorServiceMock, 'getResourceAnnotators').mockReturnValueOnce(
      of(
        new ResourceAnnotatorConfigs(
          'simple_effect_annotator',
          [
            new ResourceAnnotator('effect_annotator', 'gene_models: hg19/gene_models/ccds_v201309'),
            new ResourceAnnotator('simple_effect_annotator', 'gene_models: hg19/gene_models/ccds_v201309')
          ]
        )
      )
    );
    component.requestResourceAnnotators();
    expect(component.annotatorStep.get('annotator').value).toBe('simple_effect_annotator');
  });

  it('should set the only annotator as default', () => {
    vi.clearAllMocks(); // clear search method calls from previous tests
    component.resourceStep.get('resourceId').setValue('gene_models');
    vi.spyOn(pipelineEditorServiceMock, 'getResourceAnnotators').mockReturnValueOnce(
      of(
        new ResourceAnnotatorConfigs(
          null,
          [
            new ResourceAnnotator('effect_annotator', 'gene_models: hg19/gene_models/ccds_v201309'),
          ]
        )
      )
    );
    component.requestResourceAnnotators();
    expect(component.annotatorStep.get('annotator').value).toBe('effect_annotator');
  });

  it('should not load resources when not intersecting', () => {
    vi.spyOn(component, 'loadMore');
    component.ngAfterViewInit();
    component.isResourceTableInitialized = true;

    mockObserverCallback([{ isIntersecting: false }] as IntersectionObserverEntry[], null);
    expect(component.loadMore).not.toHaveBeenCalled();
  });

  it('should not load resources when already loading', () => {
    vi.spyOn(component, 'loadMore');
    component.ngAfterViewInit();
    component.isResourceTableInitialized = true;
    component.isLoading = true;

    mockObserverCallback([{ isIntersecting: true }] as IntersectionObserverEntry[], null);
    expect(component.loadMore).not.toHaveBeenCalled();
  });

  it('should not load resources when no more pages', () => {
    vi.spyOn(component, 'loadMore');
    component.ngAfterViewInit();
    component.isResourceTableInitialized = true;
    component.hasMore = false;

    mockObserverCallback([{ isIntersecting: true }] as IntersectionObserverEntry[], null);
    expect(component.loadMore).not.toHaveBeenCalled();
  });

  it('should load more resources when loading indicator is visible', () => {
    component.nextPage = 1;
    component.totalPages = 300;
    component.isResourceTableInitialized = true;
    vi.spyOn(component, 'loadMore');
    component.resources.set([
      new Resource(
        'mockFullId',
        'mockId',
        'str',
        0,
        '',
        ''
      )
    ]);
    const getResourcesBySearchSpy = vi.spyOn(pipelineEditorServiceMock, 'getResourcesBySearch');

    // manually trigger the observer callback
    mockObserverCallback([{ isIntersecting: true }] as IntersectionObserverEntry[], null);

    expect(component.loadMore).toHaveBeenCalledWith();
    expect(getResourcesBySearchSpy).toHaveBeenCalledWith('', '', 1);
    expect(component.nextPage).toBe(2);
    expect(component.hasMore).toBe(true);
    expect(component.resources()).toStrictEqual([
      new Resource(
        'mockFullId',
        'mockId',
        'str',
        0,
        '',
        ''
      ),
      new Resource(
        'hg19/scores/phyloP46_primates',
        'hg19/scores/phyloP46_primates',
        'position_score',
        0,
        'url/index.html',
        'phyloP46_primates summary'
      ),
      new Resource(
        'hg19/scores/phyloP46_vertebrates',
        'hg19/scores/phyloP46_vertebrates',
        'position_score',
        0,
        'url/index.html',
        'phyloP46_vertebrates summary'
      ),
      new Resource(
        'hg38/scores/phastCons100way',
        'hg38/scores/phastCons100way',
        'position_score',
        0,
        'url/index.html',
        'phastCons100way summary'
      ),
      new Resource(
        'hg38/scores/phastCons20way',
        'hg38/scores/phastCons20way',
        'position_score',
        0,
        'url/index.html',
        'phastCons20way summary'
      )
    ]);
  });

  it('should set isLoading to false when loadMore fails', () => {
    vi.spyOn(pipelineEditorServiceMock, 'getResourcesBySearch').mockReturnValueOnce(
      throwError(() => new Error('load error'))
    );
    component.resourceStep.get('resourceId').setValue('');
    component.resourceStep.get('resourceType').setValue('position_score');
    component.loadMore();
    expect(component.isLoading).toBe(false);
  });

  it('should get resource by id from resource page', () => {
    component.resources.set([
      new Resource(
        'hg19/scores/phyloP46_primates',
        'hg19/scores/phyloP46_primates',
        'position_score',
        0,
        'url/index.html',
        'phyloP46_primates summary'
      )
    ]);
    component.resourceStep.get('resourceId').setValue('hg19/scores/phyloP46_primates');
    const resource = component.getResourceById();
    expect(resource.fullId).toBe('hg19/scores/phyloP46_primates');
  });

  it('should set searchError when resource search fails', () => {
    vi.clearAllMocks();
    vi.spyOn(pipelineEditorServiceMock, 'getResourcesBySearch').mockReturnValueOnce(
      throwError(() => new Error('search failed'))
    );
    component.resourceStep.get('resourceType').setValue('genome', { emitEvent: true });
    expect(component.searchError).toBe('search failed');
  });

  it('should set errorMessage when annotator cannot be auto-selected with createWithDefaults', () => {
    component.createWithDefaults = true;
    component.resourceStep.get('resourceId').setValue('hg38/scores/phastCons20way');
    component.requestResourceAnnotators();
    expect(component.errorMessage).toBe('Error while setting annotator in step 2');
  });

  it('should set errorMessage when configuration step is invalid with createWithDefaults', () => {
    // requestResources calls getAnnotatorConfig twice in resource workflow — mock both calls
    vi.spyOn(pipelineEditorServiceMock, 'getAnnotatorConfig').mockReturnValue(of(
      new AnnotatorConfig('effect_annotator', 'url', [
        new AnnotatorConfigResource('gene_models', 'resource', 'gene_models', '', [], false, '')
      ])
    ));
    component.resourceAnnotators = new ResourceAnnotatorConfigs(null, [
      new ResourceAnnotator('effect_annotator', 'gene_models: hg19/gene_models/ccds_v201309')
    ]);
    component.annotatorStep.get('annotator').setValue('effect_annotator');
    component.createWithDefaults = true;
    component.requestResources();
    expect(component.errorMessage).toBe('Error while configuring annotator in step 3');
  });

  it('should set errorMessage when attributes are invalid with createWithDefaults', () => {
    component.createWithDefaults = true;
    component.selectedAttributes = [attributesMock[0]]; // mpc — also present in getPipelineAttributesNames mock
    component['getPipelineAttributesNames']();
    expect(component.errorMessage).toBe('Error while configuring attributes in step 4');
  });
});